"""
Lokalny Koordynator Ewakuacji – punkt startowy.

    python main.py            # serwer ACP po stdio (uruchamiany przez JetBrains IDE / Air)
    python main.py --cli      # rozmowa z agentem w terminalu (do testów)
    python main.py --init-db  # utworzenie bazy od zera (schrony, infrastruktura krytyczna)
    python main.py --backups  # lista automatycznych kopii bazy
    python main.py --restore [plik]  # przywrócenie bazy z kopii (domyślnie najnowszej)
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)


def _force_utf8() -> None:
    """Wymusza UTF-8 na stdin/stdout/stderr (na Windows cp1250 psuje polskie znaki w ACP i CLI)."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def run_acp() -> None:
    _force_utf8()
    protocol_out = sys.stdout
    sys.stdout = sys.stderr                # żadne print() nie może zepsuć protokołu na stdout
    from core.db import ensure_db
    from tools.routing import get_router
    from agent.acp_server import AcpServer
    from agent.llm import warm_up
    ensure_db()
    warm_up()                              # model ładuje się w tle, równolegle z grafem
    get_router()                           # wczytanie grafu przy starcie, nie w trakcie alarmu
    AcpServer(sys.stdin, protocol_out).serve()


def run_cli() -> None:
    _force_utf8()
    from core.db import ensure_db
    from tools.routing import get_router
    from agent.llm import Agent, warm_up
    ensure_db()
    print("Wczytuję graf ulic i model…")
    th = warm_up()
    get_router()
    th.join()
    agent = Agent(session_id="cli")
    print("Lokalny Koordynator Ewakuacji (CLI). Wpisz zgłoszenie, „exit” kończy.\n")

    def on_event(kind, data):
        if kind == "tool_call":
            print(f"  → {data['name']}({data['arguments']})")
        elif kind == "tool_result" and not data["ok"]:
            print(f"  ✗ {data['result'].get('error')}")

    while True:
        try:
            text = input("operator> ").strip()
            # wklejony tekst bywa źle zdekodowany (np. polskie znaki) – naprawiamy zamiast przerywać
            text = text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in ("exit", "quit", "koniec"):
            break
        if text:
            print("\n" + agent.run_turn(text, on_event) + "\n")


if __name__ == "__main__":
    _force_utf8()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cli", action="store_true", help="tryb terminalowy")
    p.add_argument("--init-db", action="store_true", help="utwórz bazę od zera")
    p.add_argument("--backups", action="store_true", help="lista kopii zapasowych")
    p.add_argument("--restore", nargs="?", const="", metavar="PLIK", help="przywróć bazę z kopii")
    a = p.parse_args()
    if a.backups:
        from core.backup import list_backups
        for b in list_backups():
            print(b.name)
    elif a.restore is not None:
        from core.backup import backup, restore
        print("Przywrócono:", restore(a.restore or None))
        backup("restore")
    elif a.init_db:
        from core.db import init_db
        print(init_db())
    elif a.cli:
        run_cli()
    else:
        run_acp()
