"""
Testy reguł bezpieczeństwa – bez modelu językowego, na osobnej, tymczasowej bazie
(robocza baza data/koordynator.db nie jest ruszana).

    python tests/test_logic.py        # bez dodatkowych bibliotek
    python -m pytest tests            # albo przez pytest, jeśli jest zainstalowany
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="koordynator_test_"))
os.environ.update(KOORDYNATOR_DB=str(_TMP / "test.db"), KOORDYNATOR_LOGS=str(_TMP / "logs"),
                  KOORDYNATOR_OUTPUTS=str(_TMP / "outputs"), KOORDYNATOR_BACKUPS=str(_TMP / "backups"),
                  KOORDYNATOR_MUTE="1", KOORDYNATOR_AUTO_APPROVE="1")
sys.path.insert(0, str(ROOT))

from core.db import get_conn, init_db  # noqa: E402
from tools import evacuation as ev  # noqa: E402
from tools.routing import get_router  # noqa: E402


def _fresh(threat: str = "cruise", power_outage: bool = False) -> None:
    init_db()
    ev.set_threat(threat, power_outage)


def _groups() -> list[dict]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM groups")]


# ── 1. Skażenie chemiczne: nikt nie idzie pod ziemię w strefie, ludzie uszczelniają budynek ──
def test_chemical_means_stay_sealed():
    _fresh()
    ev.add_hazard("chemical", "Plac Politechniki", 400, "test")
    res = ev.evacuate_group("Plac Politechniki", 80)
    decisions = {g["decision"] for g in res["groups"]}
    assert decisions == {"stay_sealed"}, res["summary"]


# ── 2. Wózek: schron dostępny bez schodów (lub metro z działającą windą) i trasa bez schodów ──
def test_wheelchair_gets_step_free_shelter_and_route():
    _fresh()
    ev.evacuate_group("Tamka", 3, "wózek")
    router = get_router()
    with get_conn() as conn:
        for g in conn.execute("SELECT * FROM groups WHERE decision = 'shelter' AND step_free = 1"):
            s = conn.execute("SELECT * FROM shelters WHERE id = ?", (g["shelter_id"],)).fetchone()
            assert s["step_free"] == 1 or s["needs_power"] == 1, f"wózek wysłany do {s['name']} (schody)"
            assert not router.path_has_steps(json.loads(g["route_nodes"])), "trasa ze schodami"


# ── 3. Brak prądu: windy w metrze nie działają → wózek nie trafia do metra ──
def test_blackout_no_metro_for_wheelchair():
    _fresh(power_outage=True)
    ev.evacuate_group("Plac Politechniki", 2, "wózek")
    with get_conn() as conn:
        for g in conn.execute("SELECT * FROM groups WHERE decision = 'shelter' AND step_free = 1"):
            s = conn.execute("SELECT * FROM shelters WHERE id = ?", (g["shelter_id"],)).fetchone()
            assert not s["needs_power"], f"przy braku prądu wózek wysłany do {s['name']}"
        assert conn.execute("SELECT COUNT(*) FROM groups WHERE step_free = 1").fetchone()[0] > 0


# ── 4. Żaden schron nie jest przepełniony, nawet przy dużym napływie ludzi ──
def test_no_shelter_overfilled():
    _fresh()
    for place in ["Plac Politechniki", "Nowowiejska", "Koszykowa", "Tamka", "Nowy Świat", "Plac Konstytucji"]:
        ev.evacuate_group(place, 400)
    with get_conn() as conn:
        over = conn.execute("SELECT name, occupancy, capacity FROM shelters WHERE occupancy > capacity").fetchall()
    assert not over, [dict(r) for r in over]


# ── 5. Kwoty routerów: zajęte + niewykorzystane kwoty ≤ pojemność (offline nikt nie przepełni) ──
def test_router_quotas_never_exceed_capacity():
    _fresh()
    for place in ["Plac Politechniki", "Tamka", "Nowy Świat"]:
        ev.evacuate_group(place, 250)
    with get_conn() as conn:
        bad = conn.execute("""
            SELECT s.name, s.occupancy, s.capacity, COALESCE(SUM(q.quota - q.used), 0) AS free_quota
            FROM shelters s LEFT JOIN quotas q ON q.shelter_id = s.id
            GROUP BY s.id HAVING s.occupancy + free_quota > s.capacity""").fetchall()
    assert not bad, [dict(r) for r in bad]


# ── 6. Trasy omijają strefę pożaru (poza strefą, w której grupa już stoi) ──
def test_routes_avoid_fire():
    _fresh()
    ev.add_hazard("fire", "Koszykowa", 150, "test")
    for place in ["Plac Politechniki", "Nowowiejska", "Plac Konstytucji"]:
        ev.evacuate_group(place, 100)
    router = get_router()
    with get_conn() as conn:
        hazards = [dict(r) for r in conn.execute("SELECT * FROM hazards WHERE active = 1")]
        for g in conn.execute("SELECT * FROM groups WHERE decision = 'shelter'"):
            hit = router.path_crosses(json.loads(g["route_nodes"]), hazards)
            assert hit is None, f"grupa {g['id']} ({g['location']}) idzie przez strefę {hit}"


# ── 7. Odwołanie alarmu zwalnia miejsca – drugi alarm tej samej nocy zaczyna od pustych schronów ──
def test_all_clear_releases_shelters():
    _fresh()
    ev.evacuate_group("Plac Politechniki", 120)
    ev.all_clear()
    ev.set_threat("drone")
    res = ev.evacuate_group("Plac Politechniki", 120)
    assert res["groups"][0]["decision"] == "shelter", res["summary"]
    ev.all_clear()
    with get_conn() as conn:
        phase = conn.execute("SELECT phase FROM alert_state").fetchone()["phase"]
        occupied = conn.execute("SELECT COALESCE(SUM(occupancy), 0) FROM shelters").fetchone()[0]
    assert phase == "all_clear"
    assert occupied == 0, f"po odwołaniu w schronach wciąż {occupied} os."


# ── 8. Uszkodzona baza odtwarza się z kopii zapasowej ──
def test_corrupted_db_is_restored_from_backup():
    import core.db as db
    from core.backup import backup
    from core.config import DB_PATH
    _fresh()
    assert backup("set_threat")
    with open(DB_PATH, "r+b") as f:
        f.seek(4096)
        f.write(b"\xff" * 8192)
    db._checked = False
    db.ensure_db()
    with get_conn() as conn:
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM shelters").fetchone()[0] > 0


if __name__ == "__main__":
    tests = [(n, f) for n, f in list(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"✅ {name}")
        except AssertionError as e:
            failed += 1
            print(f"❌ {name}: {e}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"💥 {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} testów zaliczonych")
    sys.exit(1 if failed else 0)
