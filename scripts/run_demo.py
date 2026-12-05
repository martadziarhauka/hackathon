"""
Odtwarza scenariusz demo (chaotyczne zgłoszenia co kilka sekund).

    python scripts/run_demo.py                   # przez agenta (lokalny model w Ollamie)
    python scripts/run_demo.py --no-llm          # tryb awaryjny: zaplanowane wywołania narzędzi, bez modelu
    python scripts/run_demo.py --delay 2 --ask   # krótsze przerwy, operator zatwierdza komunikaty w terminalu

Mapę na żywo pokazuje: streamlit run ui/dashboard.py
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def scripted(msg: dict) -> None:
    """Tryb bez modelu: wykonuje akcje zapisane w scenariuszu."""
    from agent import blackbox
    from agent.tool_registry import call_tool

    def call(name, args):
        res = call_tool(name, args)
        blackbox.log("tool_call", "demo", tool=name, arguments=args)
        blackbox.log("tool_result", "demo", tool=name, ok="error" not in res, result=res)
        return res

    def broadcast_replanned(res):
        for g in res.get("replanned_groups", []):
            print(f"   ↻ grupa {g['group_id']} przekierowana: {g['decision']} {g.get('shelter') or ''}")
            call("broadcast_alert", {"group_id": g["group_id"]})

    if not msg.get("actions"):
        print(f"   ⨯ pominięto: {msg.get('note', 'brak akcji')}")
    for a in msg.get("actions", []):
        if a.get("macro") == "evacuate":
            g = call("report_group", a["args"])
            todo = [call("assign_evacuation", {"group_id": g["group_id"]})]
            while todo:
                r = todo.pop()
                if "error" in r:
                    print("   ✗", r["error"])
                    continue
                print(f"   → grupa {r['group_id']} ({r['people']} os.): {r['decision']} "
                      f"{r.get('shelter') or ''} {r.get('walk_min') or ''}")
                b = call("broadcast_alert", {"group_id": r["group_id"]})
                print(f"   📢 {'nadano' if b.get('sent') else 'NIE nadano'}: "
                      f"{' | '.join(b.get('steps', [])[:3]) or b.get('reason') or b.get('self_check')}")
                if "split_rest" in r:
                    todo.append(r["split_rest"])
        else:
            res = call(a["tool"], a["args"])
            short = json.dumps(res, ensure_ascii=False, default=str)
            print(f"   {a['tool']}: {short[:220]}")
            broadcast_replanned(res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default=str(ROOT / "data" / "scenarios" / "atak_demo.json"))
    ap.add_argument("--no-llm", action="store_true", help="bez modelu – zaplanowane akcje")
    ap.add_argument("--delay", type=float, default=4.0, help="przerwa między zgłoszeniami [s]")
    ap.add_argument("--ask", action="store_true", help="operator zatwierdza komunikaty w terminalu")
    ap.add_argument("--keep-db", action="store_true", help="nie czyść bazy przed startem")
    a = ap.parse_args()

    if not a.ask:
        os.environ["KOORDYNATOR_AUTO_APPROVE"] = "1"
    from core.db import init_db
    from tools.routing import get_router
    if not a.keep_db:
        init_db()
    print("Wczytuję graf ulic…")
    get_router()

    agent = None
    if not a.no_llm:
        from agent.llm import Agent
        agent = Agent(session_id="demo")

    for msg in json.load(open(a.scenario, encoding="utf-8")):
        print(f"\n[{msg['channel'].upper():8}] {msg['text']}")
        if agent:
            def on_event(kind, data):
                if kind == "tool_call":
                    print(f"   → {data['name']}({json.dumps(data['arguments'], ensure_ascii=False)})")
            answer = agent.run_turn(f"[zgłoszenie nr {msg['id']}, kanał: {msg['channel']}] {msg['text']}", on_event)
            print("\n" + answer)
        else:
            scripted(msg)
        time.sleep(a.delay)


if __name__ == "__main__":
    main()
