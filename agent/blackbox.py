"""
Czarna skrzynka – lokalny dziennik audytowy: każda wiadomość operatora, wywołanie narzędzia
(z argumentami i wynikiem), zatwierdzenie i odpowiedź agenta trafia do logs/blackbox.jsonl.
"""
import json
import threading
from datetime import datetime

from core.config import LOGS

_lock = threading.Lock()


def log(kind: str, session: str = "-", **data) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "session": session, "kind": kind, **data}
    line = json.dumps(entry, ensure_ascii=False, default=str)
    with _lock, open(LOGS / "blackbox.jsonl", "a", encoding="utf-8", errors="replace") as f:
        f.write(line + "\n")


def tail(n: int = 50) -> list[dict]:
    path = LOGS / "blackbox.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-n:]
    return [json.loads(l) for l in lines if l.strip()]
