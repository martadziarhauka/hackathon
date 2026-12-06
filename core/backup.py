"""
Automatyczne kopie zapasowe bazy (rozszerzenie z zadania).

- kopia powstaje przy starcie agenta oraz po każdej zmianie stanu (alarm, zagrożenie,
  ewakuacja grupy, komunikat, odwołanie alarmu, zmiana routera, rejestracja osób),
- kopia jest robiona API `sqlite3.backup` – spójna nawet wtedy, gdy baza jest w użyciu,
- przechowujemy BACKUP_KEEP najnowszych kopii (starsze są usuwane),
- przy starcie sprawdzamy integralność bazy; uszkodzona baza jest automatycznie
  odtwarzana z ostatniej poprawnej kopii.

    python main.py --backups            # lista kopii
    python main.py --restore            # przywróć najnowszą kopię
    python main.py --restore <plik>     # przywróć wskazaną kopię
"""
import contextlib
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from core.config import BACKUP_DIR, BACKUP_KEEP, BACKUP_MIN_INTERVAL_S, DB_PATH, LOGS

_lock = threading.Lock()
_last = 0.0

# zdarzenia, po których kopia powstaje zawsze (bez limitu czasu)
ALWAYS = {"start", "set_threat", "all_clear", "restore", "before_init"}


def _ok(path: Path) -> bool:
    try:
        with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as c:
            return c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    except sqlite3.Error:
        return False


def list_backups() -> list[Path]:
    if not BACKUP_DIR.exists():
        return []
    return sorted(BACKUP_DIR.glob("koordynator_*.db"), reverse=True)


def _rotate() -> None:
    for old in list_backups()[BACKUP_KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass


def backup(reason: str = "manual") -> str | None:
    """Robi kopię bazy. Zwraca ścieżkę kopii albo None (brak bazy / zbyt szybko po poprzedniej)."""
    global _last
    if not DB_PATH.exists():
        return None
    now = time.time()
    with _lock:
        if reason not in ALWAYS and now - _last < BACKUP_MIN_INTERVAL_S:
            return None
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        safe = "".join(ch if ch.isalnum() else "_" for ch in reason)[:30]
        target = BACKUP_DIR / f"koordynator_{stamp}_{safe}.db"
        try:
            with contextlib.closing(sqlite3.connect(DB_PATH, timeout=10)) as src, \
                    contextlib.closing(sqlite3.connect(target)) as dst:
                with dst:
                    src.backup(dst)
        except sqlite3.Error:
            target.unlink(missing_ok=True)
            return None
        log = LOGS / "blackbox.jsonl"                       # kopia dziennika obok bazy
        if log.exists():
            shutil.copy2(log, BACKUP_DIR / "blackbox_latest.jsonl")
        _last = now
        _rotate()
    return str(target)


def restore(path: str | None = None) -> str:
    """Przywraca bazę z kopii (domyślnie z najnowszej poprawnej). Obecna baza trafia do *.broken."""
    candidates = [Path(path)] if path else list_backups()
    for cand in candidates:
        if cand.exists() and _ok(cand):
            with _lock:
                if DB_PATH.exists():
                    shutil.copy2(DB_PATH, str(DB_PATH) + ".broken")
                for suffix in ("-journal", "-wal", "-shm"):
                    Path(str(DB_PATH) + suffix).unlink(missing_ok=True)
                shutil.copy2(cand, DB_PATH)
            return str(cand)
    raise FileNotFoundError("Brak poprawnej kopii zapasowej do przywrócenia.")


def check_and_recover() -> str | None:
    """Przy starcie: jeśli baza jest uszkodzona, odtwarza ją z ostatniej dobrej kopii."""
    if DB_PATH.exists() and not _ok(DB_PATH):
        try:
            return restore()
        except FileNotFoundError:
            return None
    return None
