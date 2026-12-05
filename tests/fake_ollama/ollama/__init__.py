"""Atrapa biblioteki ollama do testów bez modelu: odtwarza zaplanowane wywołania narzędzi."""
import json
from types import SimpleNamespace as NS

PLAN = [
    [("set_threat", {"threat": "cruise"})],
    [("report_group", {"location": "Plac Politechniki", "people": 120, "needs": ""})],
    [("assign_evacuation", {"group_id": 1})],
    [("broadcast_alert", {"group_id": 1, "language": "pl"})],
]


class Client:
    def chat(self, model, messages, tools=None, options=None):
        n_tool_rounds = sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "assistant"
                            and m.get("tool_calls"))
        if n_tool_rounds < len(PLAN):
            calls = [NS(function=NS(name=n, arguments=a)) for n, a in PLAN[n_tool_rounds]]
            return NS(message=NS(content="", tool_calls=calls))
        last = [m for m in messages if isinstance(m, dict) and m.get("role") == "tool"][-1]
        return NS(message=NS(content="**Decyzje:** grupa 1 → schron. Wynik: " + last["content"][:120],
                             tool_calls=None))
