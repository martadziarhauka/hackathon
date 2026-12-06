"""
Wspólna baza SQLite projektu.

Użycie:
    python -m core.db          # tworzy bazę od zera i ładuje dane
W kodzie:
    from core.db import get_conn
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM shelters").fetchall()
"""
import contextlib
import csv
import re
import sqlite3
import sys
from pathlib import Path
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import CRITICAL_RADIUS_M, DATA, DB_PATH, DEFAULT_UNIT
from core.geo import nearest_street, sector_of
from core.geo import haversine_m

SCHEMA = Path(__file__).resolve().parent / "schema.sql"
VALID_TYPES = {"underground", "building", "open_space"}


@contextlib.contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Połączenie z bazą (zamykane po wyjściu z bloku `with`); wiersze dostępne jak słowniki."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            yield conn
    finally:
        conn.close()


def db_fingerprint() -> str:
    """Szybka sygnatura aktualnego stanu bazy (do odświeżania mapy w czasie rzeczywistym tylko po zmianie)."""
    ensure_db()
    with get_conn() as conn:
        a = conn.execute("SELECT phase, threat, power_outage, updated_at FROM alert_state WHERE id = 1").fetchone()
        h = conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(SUM(active), 0) FROM hazards").fetchone()
        g = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(SUM(CASE WHEN status='assigned' THEN people ELSE 0 END), 0), "
            "COALESCE(SUM(COALESCE(shelter_id, 0)), 0) FROM groups"
        ).fetchone()
        s = conn.execute(
            "SELECT COALESCE(SUM(occupancy), 0), SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) FROM shelters"
        ).fetchone()
        b = conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM broadcasts").fetchone()
        r = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN ai_advice IS NOT NULL THEN 1 ELSE 0 END), "
            "COALESCE(SUM(COALESCE(group_id, 0)), 0) FROM residents"
        ).fetchone()
        pr = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) FROM pending_reports"
        ).fetchone()
    return "|".join(str(x) for row in (a, h, g, s, b, r, pr) for x in (tuple(row) if row else ()))


def _int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _default_kind(row: dict) -> str:
    if row.get("kind"):
        return row["kind"]
    return {"underground": "metro", "open_space": "park", "building": "mds"}[row["type"]]


_NAMELESS = re.compile(r"^(Garaż podziemny|Parking|Plac|Park)( \(\d+\))?$")


def _readable_name(name: str, lat: float, lon: float, used: dict) -> str:
    """Obiekty bez nazwy w OSM („Garaż podziemny (7)”) dostają nazwę od najbliższej ulicy,
    żeby komunikat mówił człowiekowi, dokąd iść: „Garaż podziemny – ul. Koszykowa”."""
    m = _NAMELESS.match(name or "")
    if m:
        try:
            street = nearest_street(lat, lon, max_m=150)   # garaż bywa w głębi kwartału
        except Exception:  # noqa: BLE001 – brak street_points.csv → zostaje nazwa z pliku
            street = None
        if street:
            base = f"{m.group(1)} – ul. {street}" if not street.lower().startswith(("plac", "al", "rondo", "most", "skwer"))\
                else f"{m.group(1)} – {street}"
        else:
            base = f"{m.group(1)} – {sector_of(lat, lon)}"     # brak ulicy w pobliżu → nazwa sektora
        used[base] = used.get(base, 0) + 1
        return base if used[base] == 1 else f"{base} ({used[base]})"
    return name


def load_shelters(conn: sqlite3.Connection) -> int:
    """Ładuje wszystkie pliki data/shelters_*.csv do tabeli shelters.

    Wymagane kolumny: name, type, lat, lon, capacity.
    Opcjonalne: kind, step_free (0/1), needs_power (0/1), note, source.
    """
    count = 0
    used: dict[str, int] = {}
    for path in sorted(DATA.glob("shelters_*.csv")):
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("type") not in VALID_TYPES:
                    continue
                kind = _default_kind(row)
                # metro: bez schodów tylko windą → nie działa bez prądu
                default_power = 1 if kind == "metro" else 0
                default_step_free = 1 if kind == "parking" else 0  # podjazd dla aut
                name = _readable_name(row["name"], float(row["lat"]), float(row["lon"]), used)
                conn.execute(
                    """INSERT INTO shelters (name, type, kind, lat, lon, capacity,
                                             step_free, needs_power, note, source)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (name, row["type"], kind, float(row["lat"]), float(row["lon"]),
                     _int(row["capacity"], 100),
                     _int(row.get("step_free"), default_step_free),
                     _int(row.get("needs_power"), default_power),
                     row.get("note") or None,
                     row.get("source") or path.name),
                )
                count += 1
    return count


# Z „urzędów” w OSM (118 w obszarze: urzędy miar, fundusze, inspektoraty…) jako możliwe cele ataku
# traktujemy tylko ośrodki władzy, wojsko, służby i zarządzanie kryzysowe. Pozostałe kategorie
# (podstacje, dworce, obiekty wojskowe) – wszystkie.
_TARGET_GOV = re.compile(
    r"ministerstw|kancelaria (prezydenta|prezesa|sejmu|senatu)|^sejm|^senat|komisji sejmowych|belweder"
    r"|trybunał konstytucyjny|dowództw|sztab|służba (wywiadu|kontrwywiadu)|agencja (uzbrojenia|wywiadu|bezpiecz)"
    r"|rządowe centrum bezpieczeństwa|centralne biuro antykorupcyjne|państwowa agencja atomistyki"
    r"|^urząd (m\.st\.|miasta stołecznego)|komenda (główna policji|miejska państwowej straży)", re.I)


def _is_target(row: dict, metro_names: set) -> bool:
    name, kind = (row.get("name") or "").strip(), row.get("kind")
    if kind == "government":
        return bool(_TARGET_GOV.search(name))
    if kind == "railway_station":       # stacje metra to nasze schrony, nie cele; WKD – mały przystanek
        return name not in metro_names and "WKD" not in name
    if kind == "power":                 # sieć 110 kV (RPZ/GPZ); podstacje tramwajowe i 15 kV pomijamy
        return bool(re.search(r"110|RPZ|GPZ|elektrociep", name))
    if kind == "military":              # bunkry z II wojny (Ringstand) to zabytki
        return "ringstand" not in name.lower()
    return True


def load_critical(conn: sqlite3.Connection) -> int:
    """Ładuje data/critical_*.csv (name, kind, lat, lon, source)."""
    count = 0
    metro_names = {r["name"] for r in conn.execute("SELECT name FROM shelters WHERE kind = 'metro'")}
    for path in sorted(DATA.glob("critical_*.csv")):
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if not _is_target(row, metro_names):
                    continue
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


def load_routers(conn: sqlite3.Connection) -> int:
    """Routery sieci kryzysowej: data/routers.csv (id, name, lat, lon)."""
    path = DATA / "routers.csv"
    if not path.exists():
        return 0
    count = 0
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            conn.execute("INSERT INTO routers (id, name, lat, lon) VALUES (?, ?, ?, ?)",
                         (row["id"].upper(), row["name"], float(row["lat"]), float(row["lon"])))
            count += 1
    return count


def nearest_router(conn: sqlite3.Connection, lat: float, lon: float, max_m: float = 400) -> str | None:
    best, best_d = None, max_m
    for r in conn.execute("SELECT id, lat, lon FROM routers"):
        d = haversine_m(lat, lon, r["lat"], r["lon"])
        if d <= best_d:
            best, best_d = r["id"], d
    return best


def load_residents(conn: sqlite3.Connection) -> int:
    """Ładuje mieszkańców zarejestrowanych wcześniej: data/residents_*.csv."""
    from core.geo import geocode
    count = 0
    for path in sorted(DATA.glob("residents_*.csv")):
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    place = geocode(row["location"])
                except ValueError:
                    continue
                conn.execute(
                    """INSERT INTO residents (code, name, location, lat, lon, people, needs,
                                              age_info, floor, has_elevator, details, unit, router_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (row["code"].upper(), row["name"], place["matched"], place["lat"], place["lon"],
                     _int(row.get("people"), 1), row.get("needs") or None,
                     row.get("age_info") or None, _int(row.get("floor"), 0),
                     _int(row.get("has_elevator"), 0), row.get("details") or None,
                     (row.get("unit") or DEFAULT_UNIT).strip() or DEFAULT_UNIT,
                     nearest_router(conn, place["lat"], place["lon"])),
                )
                count += 1
    return count


def init_db(reset: bool = True) -> dict:
    """Tworzy bazę według schema.sql i ładuje dane z katalogu data/."""
    if reset:
        from core.backup import backup
        backup("before_init")                       # stara baza nie ginie bez śladu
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
        n_rt = load_routers(conn)
        n_res = load_residents(conn)
    return {"shelters": n_sh, "critical_sites": n_cr, "near_critical": n_near, "residents": n_res,
            "routers": n_rt}


_MIGRATIONS = {  # kolumny dodane w nowszych wersjach – dopisywane do starej bazy
    "groups": {
        "router_id": "TEXT",
        "synced": "INTEGER NOT NULL DEFAULT 1",
        "unit": "TEXT NOT NULL DEFAULT 'Kampus PW'",
    },
    "residents": {
        "router_id": "TEXT",
        "age_info": "TEXT",
        "floor": "INTEGER NOT NULL DEFAULT 0",
        "has_elevator": "INTEGER NOT NULL DEFAULT 0",
        "details": "TEXT",
        "ai_advice": "TEXT",
        "unit": "TEXT NOT NULL DEFAULT 'Kampus PW'",
    },
}
_checked = False


def ensure_db() -> None:
    """Tworzy bazę, jeśli nie istnieje; starszą bazę uzupełnia o nowe tabele i kolumny."""
    global _checked
    from core.backup import backup, check_and_recover
    restored = check_and_recover()                  # uszkodzona baza → ostatnia dobra kopia
    if restored:
        print(f"Baza była uszkodzona – przywrócono kopię {restored}", file=sys.stderr)
    if not DB_PATH.exists():
        init_db()
        _checked = True
        return
    if _checked:
        return
    with get_conn() as conn:
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))      # CREATE TABLE IF NOT EXISTS
        for table, cols in _MIGRATIONS.items():
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for col, decl in cols.items():
                if col not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        if not conn.execute("SELECT 1 FROM routers LIMIT 1").fetchone():
            load_routers(conn)
    _checked = True
    backup("start")


if __name__ == "__main__":
    stats = init_db()
    print(f"Baza gotowa: {DB_PATH}")
    print(f"  schrony: {stats['shelters']}, infrastruktura krytyczna: {stats['critical_sites']}, "
          f"schrony w pobliżu infrastruktury krytycznej: {stats['near_critical']}, "
          f"zarejestrowani mieszkańcy: {stats['residents']}, routery: {stats['routers']}")
    with get_conn() as conn:
        for r in conn.execute("SELECT type, kind, COUNT(*) n, SUM(capacity) cap "
                              "FROM shelters GROUP BY type, kind ORDER BY type"):
            print(f"  {r['type']:<12} {r['kind']:<8} {r['n']:>3} obiektów, pojemność {r['cap']}")
