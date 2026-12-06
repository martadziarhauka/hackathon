"""
Pętla agenta: lokalny model (Ollama) + wywoływanie narzędzi (tool calling).

Agent.run_turn(tekst) → model decyduje, które narzędzia wywołać → wyniki wracają do modelu
→ model odpowiada operatorowi. Każdy krok trafia do czarnej skrzynki.
"""
import json
import re
import uuid
from typing import Callable

from agent import blackbox
from agent.prompts import SYSTEM_PROMPT
from agent.tool_registry import SCHEMAS, call_tool
from core.config import MAX_TOOL_ROUNDS, OLLAMA_KEEP_ALIVE, OLLAMA_MODEL, OLLAMA_OPTIONS

Event = Callable[[str, dict], None]
MAX_HISTORY = 40


def _client():
    import ollama
    return ollama.Client()


def _fallback_tool_calls(content: str) -> list[dict]:
    """Niektóre modele zwracają wywołanie narzędzia jako tekst JSON – próbujemy je odczytać."""
    calls = []
    for block in re.findall(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", content or "", re.S) or \
            re.findall(r"^\s*(\{\s*\"name\".*\})\s*$", content or "", re.S):
        try:
            obj = json.loads(block)
            calls.append({"name": obj["name"], "arguments": obj.get("arguments") or obj.get("parameters") or {}})
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
    return calls


_THREAT_WORDS = [("balistyczn", "ballistic"), ("manewruj", "cruise"), ("dron", "drone")]


def _safety_net(text: str, already_called: set) -> list[dict]:
    """Reguła awaryjna: jeśli model nie wywołał żadnego narzędzia, a wiadomość to oficjalny alarm
    albo jego odwołanie – wywołujemy właściwe narzędzie sami (zapisywane w czarnej skrzynce)."""
    t = text.lower()
    official = any(k in t for k in ("alert rcb", "rso", "ogłaszam alarm", "oglaszam alarm", "komunikat służb"))
    if not official:
        return []
    if "odwoł" in t or "odwol" in t:
        return [] if "all_clear" in already_called else [{"name": "all_clear", "arguments": {}}]
    for word, threat in _THREAT_WORDS:
        if word in t and "set_threat" not in already_called:
            return [{"name": "set_threat",
                     "arguments": {"threat": threat, "power_outage": "prąd" in t or "blackout" in t}}]
    return []


def _text_calls(content: str) -> list[dict]:
    """Model czasem pisze wywołanie jako tekst: nazwa(arg="x", n=5). Odczytujemy je bezpiecznie
    (tylko znane narzędzia, tylko stałe wartości – bez wykonywania kodu)."""
    import ast
    from agent.tool_registry import BY_NAME
    calls = []
    for name, args in re.findall(r"\b([a-z_]+)\(([^()]*)\)", content or ""):
        if name in ("report_group", "assign_evacuation"):   # stare nazwy → jedno narzędzie dla grup
            name = "evacuate_group"
        if name not in BY_NAME:
            continue
        try:
            node = ast.parse(f"f({args})", mode="eval").body
            kwargs = {k.arg: ast.literal_eval(k.value) for k in node.keywords if k.arg}
        except (SyntaxError, ValueError):
            continue
        calls.append({"name": name, "arguments": kwargs})
        break                                       # jedno na rundę – wynik wraca do modelu
    return calls


def _compact(result: dict, limit: int = 3500) -> str:
    text = json.dumps(result, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "…(skrócono)"


def warm_up(model: str = OLLAMA_MODEL, background: bool = True):
    """Progrzewa model przy starcie: Ollama ładuje go do pamięci i zapamiętuje przetworzony
    prompt systemowy z opisami narzędzi. Dzięki temu pierwszy alarm nie czeka 30–60 s."""
    import sys
    import threading
    import time

    def _run():
        t0 = time.time()
        try:
            _client().chat(model=model, tools=SCHEMAS, keep_alive=OLLAMA_KEEP_ALIVE,
                           messages=[{"role": "system", "content": SYSTEM_PROMPT},
                                     {"role": "user", "content": "test"}],
                           options={**OLLAMA_OPTIONS, "num_predict": 1})
            print(f"Model {model} gotowy ({time.time() - t0:.0f} s).", file=sys.stderr)
            blackbox.log("warm_up", "-", model=model, seconds=round(time.time() - t0, 1))
        except Exception as e:  # noqa: BLE001 – brak Ollamy nie blokuje startu
            print(f"Nie udało się progrzać modelu {model}: {e}", file=sys.stderr)

    if background:
        th = threading.Thread(target=_run, daemon=True)
        th.start()
        return th
    _run()
    return None


class Agent:
    def __init__(self, session_id: str = "cli", model: str = OLLAMA_MODEL,
                 allowed_tools: set[str] | None = None, system_prompt: str = SYSTEM_PROMPT):
        self.session_id = session_id
        self.model = model
        self.allowed_tools = set(allowed_tools) if allowed_tools is not None else None
        self.messages: list = [{"role": "system", "content": system_prompt}]
        self.cancelled = False

    def _schemas(self) -> list[dict]:
        if self.allowed_tools is None:
            return SCHEMAS
        return [s for s in SCHEMAS if s["function"]["name"] in self.allowed_tools]

    def _trim(self) -> None:
        if len(self.messages) > MAX_HISTORY:
            # zostawiamy prompt systemowy i najnowsze wiadomości, zaczynając od wiadomości operatora
            tail = self.messages[-MAX_HISTORY:]
            while tail and (tail[0].get("role") if isinstance(tail[0], dict) else tail[0].role) != "user":
                tail = tail[1:]
            self.messages = self.messages[:1] + tail

    def run_turn(self, text: str, on_event: Event | None = None) -> str:
        emit = on_event or (lambda kind, data: None)
        self.cancelled = False
        blackbox.log("operator", self.session_id, text=text)
        self.messages.append({"role": "user", "content": text})
        self._trim()
        client = _client()
        called: set = set()

        schemas = self._schemas()
        for _ in range(MAX_TOOL_ROUNDS):
            if self.cancelled:
                return "Przerwano."
            resp = client.chat(model=self.model, messages=self.messages, tools=schemas,
                               options=OLLAMA_OPTIONS, keep_alive=OLLAMA_KEEP_ALIVE)
            msg = resp.message
            calls = [{"name": c.function.name, "arguments": dict(c.function.arguments or {})}
                     for c in (msg.tool_calls or [])]
            if not calls:
                calls = _fallback_tool_calls(msg.content)
            if not calls:
                calls = _text_calls(msg.content)
                if calls:
                    blackbox.log("text_call_parsed", self.session_id, tool=calls[0]["name"],
                                 note="model zapisał wywołanie jako tekst")
            if not calls and not called and self.allowed_tools is None:
                calls = _safety_net(text, called)
                if calls:
                    blackbox.log("safety_net", self.session_id, tool=calls[0]["name"],
                                 note="model nie wywołał narzędzia przy oficjalnym komunikacie")
            if not calls:
                answer = (msg.content or "").strip()
                self.messages.append({"role": "assistant", "content": answer})
                blackbox.log("agent_answer", self.session_id, text=answer)
                emit("message", {"text": answer})
                return answer

            self.messages.append({"role": "assistant", "content": msg.content or "",
                                  "tool_calls": [{"function": c} for c in calls]})
            for c in calls:
                called.add(c["name"])
                call_id = f"call_{uuid.uuid4().hex[:8]}"
                emit("tool_call", {"id": call_id, "name": c["name"], "arguments": c["arguments"]})
                blackbox.log("tool_call", self.session_id, tool=c["name"], arguments=c["arguments"])
                if self.allowed_tools is not None and c["name"] not in self.allowed_tools:
                    result = {"error": f"Brak uprawnień do narzędzia „{c['name']}” w trybie mieszkańca."}
                else:
                    result = call_tool(c["name"], c["arguments"])
                ok = "error" not in result
                blackbox.log("tool_result", self.session_id, tool=c["name"], ok=ok, result=result)
                emit("tool_result", {"id": call_id, "name": c["name"], "result": result, "ok": ok})
                self.messages.append({"role": "tool", "content": _compact(result), "tool_name": c["name"]})

        answer = "Przekroczono limit kroków – sprawdź stan (get_status) i spróbuj ponownie."
        emit("message", {"text": answer})
        return answer
