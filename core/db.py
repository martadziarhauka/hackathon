"""
Wspólna baza SQLite projektu.

Użycie:
    python -m core.db          # tworzy bazę od zera i ładuje dane
W kodzie:
    from core.db import get_conn
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM shelters").fetchall()
"""
import csv
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import CRITICAL_RADIUS_M, DATA, DB_PATH
from core.geo import haversine_m

SCHEMA = Path(__file__).resolve().parent / "schema.sql"
VALID_TYPES = {"underground", "building", "open_space"}


def get_conn() -> sqlite3.Connection:
    """Połączenie z bazą; wiersze dostępne jak słowniki: row['name']."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _default_kind(row: dict) -> str:
    if row.get("kind"):
        return row["kind"]
    return {"underground": "metro", "open_space": "park", "building": "mds"}[row["type"]]


def load_shelters(conn: sqlite3.Connection) -> int:
    """Ładuje wszystkie pliki data/shelters_*.csv do tabeli shelters.

    Wymagane kolumny: name, type, lat, lon, capacity.
    Opcjonalne: kind, step_free (0/1), needs_power (0/1), note, source.
    """
    count = 0
    for path in sorted(DATA.glob("shelters_*.csv")):
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("type") not in VALID_TYPES:
                    continue
                kind = _default_kind(row)
                # metro: bez schodów tylko windą → nie działa bez prądu
                default_power = 1 if kind == "metro" else 0
                default_step_free = 1 if kind == "parking" else 0  # podjazd dla aut
                conn.execute(
                    """INSERT INTO shelters (name, type, kind, lat, lon, capacity,
                                             step_free, needs_power, note, source)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (row["name"], row["type"], kind, float(row["lat"]), float(row["lon"]),
                     _int(row["capacity"], 100),
                     _int(row.get("step_free"), default_step_free),
                     _int(row.get("needs_power"), default_power),
                     row.get("note") or None,
                     row.get("source") or path.name),
                )
                count += 1
    return count


def load_critical(conn: sqlite3.Connection) -> int:
    """Ładuje data/critical_*.csv (name, kind, lat, lon, source)."""
    count = 0
    for path in sorted(DATA.glob("critical_*.csv")):
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                conn.execute(
                    "INSERT INTO critical_sites (name, kind, lat, lon, source) VALUES (?, ?, ?, ?, ?)",
                    (row["name"], row.get("kind"), float(row["lat"]), float(row["lon"]),
                     row.get("source") or path.name),
                )
                count += 1
    return count


def mark_near_critical(conn: sqlite3.Connection) -> int:
    """Oznacza schrony leżące bliżej niż CRITICAL_RADIUS_M od infrastruktury krytycznej."""
    sites = conn.execute("SELECT name, lat, lon FROM critical_sites").fetchall()
    marked = 0
    for s in conn.execute("SELECT id, lat, lon FROM shelters").fetchall():
        near = [(haversine_m(s["lat"], s["lon"], c["lat"], c["lon"]), c["name"]) for c in sites]
        near = [n for n in near if n[0] <= CRITICAL_RADIUS_M]
        if near:
            conn.execute("UPDATE shelters SET near_critical = ? WHERE id = ?", (min(near)[1], s["id"]))
            marked += 1
    return marked


def init_db(reset: bool = True) -> dict:
    """Tworzy bazę według schema.sql i ładuje dane z katalogu data/."""
    if reset:
        for suffix in ("", "-journal", "-wal", "-shm"):
            p = Path(str(DB_PATH) + suffix)
            if p.exists():
                p.unlink()
    with get_conn() as conn:
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        conn.execute("INSERT OR IGNORE INTO alert_state (id, phase) VALUES (1, 'none')")
        n_sh = load_shelters(conn)
        n_cr = load_critical(conn)
        n_near = mark_near_critical(conn)
    return {"shelters": n_sh, "critical_sites": n_cr, "near_critical": n_near}


def ensure_db() -> None:
    """Tworzy bazę, jeśli jeszcze nie istnieje (wywoływane przy starcie agenta)."""
    if not DB_PATH.exists():
        init_db()


if __name__ == "__main__":
    stats = init_db()
    print(f"Baza gotowa: {DB_PATH}")
    print(f"  schrony: {stats['shelters']}, infrastruktura krytyczna: {stats['critical_sites']}, "
          f"schrony w pobliżu infrastruktury krytycznej: {stats['near_critical']}")
    with get_conn() as conn:
        for r in conn.execute("SELECT type, kind, COUNT(*) n, SUM(capacity) cap "
                              "FROM shelters GROUP BY type, kind ORDER BY type"):
            print(f"  {r['type']:<12} {r['kind']:<8} {r['n']:>3} obiektów, pojemność {r['cap']}")
