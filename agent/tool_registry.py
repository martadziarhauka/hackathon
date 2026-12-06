"""
Automatyczne opisy narzędzi (JSON Schema) dla modelu – z sygnatur i docstringów funkcji
w tools/contracts.py. Nie trzeba ich pisać ręcznie.
"""
import inspect
import json
import re

from core.backup import backup
from tools.contracts import TITLES, TOOLS

# narzędzia, które zmieniają stan bazy → po nich automatyczna kopia zapasowa
MUTATING = {"set_threat", "add_hazard", "report_shelter_status", "evacuate_group", "broadcast_alert",
            "all_clear", "set_router_online", "register_person", "link_family", "save_resident_advice"}

_PY_TO_JSON = {str: "string", int: "integer", float: "number", bool: "boolean"}


def _parse_doc(doc: str) -> tuple[str, dict[str, str]]:
    doc = inspect.cleandoc(doc or "")
    parts = re.split(r"\n\s*Args:\s*\n", doc, maxsplit=1)
    summary = " ".join(parts[0].split())
    params: dict[str, str] = {}
    if len(parts) > 1:
        current = None
        for line in parts[1].splitlines():
            m = re.match(r"\s*(\w+):\s*(.*)", line)
            if m and not line.startswith(" " * 8):
                current = m.group(1)
                params[current] = m.group(2).strip()
            elif current and line.strip():
                params[current] += " " + line.strip()
    return summary, params


def tool_schema(fn) -> dict:
    summary, docs = _parse_doc(fn.__doc__)
    props, required = {}, []
    for name, p in inspect.signature(fn).parameters.items():
        props[name] = {"type": _PY_TO_JSON.get(p.annotation, "string"), "description": docs.get(name, name)}
        if p.default is inspect.Parameter.empty:
            required.append(name)
    return {"type": "function",
            "function": {"name": fn.__name__, "description": summary,
                         "parameters": {"type": "object", "properties": props, "required": required}}}


SCHEMAS = [tool_schema(f) for f in TOOLS]
BY_NAME = {f.__name__: f for f in TOOLS}


def call_tool(name: str, args: dict) -> dict:
    """Wywołuje narzędzie; błędy zwraca jako wynik, żeby model mógł się poprawić."""
    if name == "report_group":                 # stara nazwa → jedno narzędzie dla grup
        name = "evacuate_group"
    fn = BY_NAME.get(name)
    if fn is None:
        return {"error": f"Nieznane narzędzie „{name}”. Dostępne: {', '.join(BY_NAME)}"}
    sig = inspect.signature(fn)
    clean = {}
    for k, v in (args or {}).items():
        if k not in sig.parameters:
            continue
        param = sig.parameters[k]
        if v is None and param.default is not inspect.Parameter.empty:
            continue
        ann = param.annotation
        try:
            if ann is int:
                v = int(float(v))
            elif ann is float:
                v = float(v)
            elif ann is bool and isinstance(v, str):
                v = v.strip().lower() in ("true", "1", "tak", "yes")
        except (TypeError, ValueError):
            pass
        clean[k] = v
    try:
        result = fn(**clean)
    except Exception as e:  # noqa: BLE001 – błąd trafia do modelu i do czarnej skrzynki
        return {"error": f"{type(e).__name__}: {e}"}
    if name in MUTATING and not (isinstance(result, dict) and result.get("error")):
        backup(name)
    return result


def title(name: str) -> str:
    return TITLES.get(name, name)


if __name__ == "__main__":
    print(json.dumps(SCHEMAS, ensure_ascii=False, indent=2))
