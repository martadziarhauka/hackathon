"""
Serwer ACP (Agent Client Protocol) po stdio – pozwala uruchomić agenta w JetBrains IDE (wtyczka Air).

Protokół: JSON-RPC 2.0, jedna wiadomość JSON na linię (stdin/stdout).
Obsługiwane: initialize, authenticate, session/new, session/prompt, session/cancel,
powiadomienia session/update (wiadomość, wywołania narzędzi) oraz session/request_permission
(operator zatwierdza komunikaty i odwołanie alarmu w oknie IDE).

stdout jest zarezerwowany WYŁĄCZNIE dla protokołu – logi idą na stderr.
"""
import json
import sys
import threading
import uuid

from agent import blackbox
from agent.llm import Agent
from agent.tool_registry import title
from core import runtime

PROTOCOL_VERSION = 1
PERMISSION_TIMEOUT_S = 300
KIND = {"get_status": "read", "find_shelters": "search", "find_person": "search", "check_family": "read",
        "unaccompanied_minors": "read", "what_to_take": "read", "get_procedure": "search", "router_status": "read",
        "assess_personal_situation": "read", "list_complex_residents": "read", "get_resident_profile": "read"}


def log(*args):
    print(*args, file=sys.stderr, flush=True)


class AcpServer:
    def __init__(self, inp=None, out=None):
        self.inp = inp or sys.stdin
        self.out = out or sys.stdout
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, dict] = {}         # odpowiedzi na nasze żądania (np. zgody)
        self._next_id = 1000
        self.sessions: dict[str, Agent] = {}
        self._current_call = threading.local()

    # ── wysyłanie ─────────────────────────────────────────────────────────
    def send(self, msg: dict) -> None:
        line = json.dumps({"jsonrpc": "2.0", **msg}, ensure_ascii=False)
        with self._write_lock:
            self.out.write(line + "\n")
            self.out.flush()

    def respond(self, req_id, result=None, error=None) -> None:
        self.send({"id": req_id, "error": error} if error else {"id": req_id, "result": result})

    def notify(self, method: str, params: dict) -> None:
        self.send({"method": method, "params": params})

    def update(self, session_id: str, update: dict) -> None:
        self.notify("session/update", {"sessionId": session_id, "update": update})

    def request(self, method: str, params: dict, timeout: float, session_id: str | None = None) -> dict | None:
        """Żądanie agent → klient; czeka na odpowiedź (czytaną przez główny wątek)."""
        with self._pending_lock:
            self._next_id += 1
            req_id = self._next_id
            slot = {"event": threading.Event(), "response": None, "session_id": session_id}
            self._pending[req_id] = slot
        self.send({"id": req_id, "method": method, "params": params})
        slot["event"].wait(timeout)
        with self._pending_lock:
            self._pending.pop(req_id, None)
        return slot["response"]

    # ── zgoda operatora ───────────────────────────────────────────────────
    def request_permission(self, session_id: str, title_: str, details: str) -> bool:
        call_id = getattr(self._current_call, "id", None) or f"call_{uuid.uuid4().hex[:8]}"
        self.update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": call_id,
                                 "status": "pending", "title": title_,
                                 "content": [{"type": "content", "content": {"type": "text", "text": details}}]})
        resp = self.request("session/request_permission", {
            "sessionId": session_id,
            "toolCall": {"toolCallId": call_id, "title": title_, "kind": "execute", "status": "pending",
                         "content": [{"type": "content", "content": {"type": "text", "text": details}}]},
            "options": [
                {"optionId": "approve", "name": "Zatwierdź i nadaj", "kind": "allow_once"},
                {"optionId": "reject", "name": "Odrzuć", "kind": "reject_once"},
            ]}, PERMISSION_TIMEOUT_S, session_id=session_id)
        outcome = ((resp or {}).get("result") or {}).get("outcome") or {}
        approved = outcome.get("outcome") == "selected" and outcome.get("optionId") == "approve"
        if approved:
            self.update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": call_id,
                                     "status": "in_progress"})
        blackbox.log("approval", session_id, title=title_, approved=approved, details=details)
        return approved

    # ── obsługa wiadomości ────────────────────────────────────────────────
    def handle(self, msg: dict) -> None:
        if "method" not in msg:                      # odpowiedź klienta na nasze żądanie
            with self._pending_lock:
                slot = self._pending.get(msg.get("id"))
            if slot:
                slot["response"] = msg
                slot["event"].set()
            return
        method, params, req_id = msg["method"], msg.get("params") or {}, msg.get("id")
        try:
            if method == "initialize":
                self.respond(req_id, {
                    "protocolVersion": PROTOCOL_VERSION,
                    "agentCapabilities": {"loadSession": False,
                                          "promptCapabilities": {"image": False, "audio": False,
                                                                 "embeddedContext": True}},
                    "agentInfo": {"name": "koordynator-ewakuacji", "title": "Lokalny Koordynator Ewakuacji",
                                  "version": "1.0.0"},
                    "authMethods": []})
            elif method == "authenticate":
                self.respond(req_id, {})
            elif method == "session/new":
                sid = f"sess_{uuid.uuid4().hex[:12]}"
                self.sessions[sid] = Agent(session_id=sid)
                blackbox.log("session_new", sid, cwd=params.get("cwd"))
                self.respond(req_id, {"sessionId": sid})
            elif method == "session/prompt":
                threading.Thread(target=self._prompt, args=(req_id, params), daemon=True).start()
            elif method == "session/cancel":
                sid = params.get("sessionId")
                agent = self.sessions.get(sid)
                if agent:
                    agent.cancelled = True
                # wybudź ewentualne oczekujące session/request_permission tej sesji
                with self._pending_lock:
                    waiting = [s for s in self._pending.values() if s.get("session_id") == sid]
                for slot in waiting:
                    slot["event"].set()
            elif method == "session/set_mode":
                self.respond(req_id, {})
            elif req_id is not None:
                self.respond(req_id, error={"code": -32601, "message": f"Method not found: {method}"})
        except Exception as e:  # noqa: BLE001
            log("ACP error:", e)
            if req_id is not None:
                self.respond(req_id, error={"code": -32603, "message": str(e)})

    def _prompt(self, req_id, params: dict) -> None:
        sid = params.get("sessionId")
        agent = self.sessions.get(sid)
        if agent is None:
            agent = self.sessions[sid] = Agent(session_id=sid)
        text = "\n".join(b.get("text", "") if b.get("type") == "text"
                         else (b.get("resource") or {}).get("text", "")
                         for b in params.get("prompt", []))

        def on_event(kind: str, data: dict) -> None:
            if kind == "tool_call":
                self._current_call.id = data["id"]
                self.update(sid, {"sessionUpdate": "tool_call", "toolCallId": data["id"],
                                  "title": f"{title(data['name'])} ({data['name']})",
                                  "kind": KIND.get(data["name"], "execute"), "status": "in_progress",
                                  "rawInput": data["arguments"]})
            elif kind == "tool_result":
                text_out = json.dumps(data["result"], ensure_ascii=False, indent=1, default=str)
                self.update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": data["id"],
                                  "status": "completed" if data["ok"] else "failed",
                                  "content": [{"type": "content",
                                               "content": {"type": "text", "text": text_out[:4000]}}]})
            elif kind == "message":
                self.update(sid, {"sessionUpdate": "agent_message_chunk",
                                  "content": {"type": "text", "text": data["text"]}})

        runtime.set_approver(lambda t, d: self.request_permission(sid, t, d))
        try:
            agent.run_turn(text, on_event)
            self.respond(req_id, {"stopReason": "cancelled" if agent.cancelled else "end_turn"})
        except Exception as e:  # noqa: BLE001
            log("prompt error:", repr(e))
            hint = (" Czy Ollama działa (aplikacja Ollama uruchomiona, model pobrany)?"
                    if "connect" in str(e).lower() else "")
            self.update(sid, {"sessionUpdate": "agent_message_chunk",
                              "content": {"type": "text", "text": f"Błąd agenta: {e}.{hint}"}})
            self.respond(req_id, {"stopReason": "end_turn"})
        finally:
            runtime.set_approver(None)

    def serve(self) -> None:
        for line in self.inp:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                log("Niepoprawny JSON:", line[:200])
                continue
            self.handle(msg)
