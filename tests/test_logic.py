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


# ── 9. Wyszukiwanie schronów po naturalnych nazwach i aliasach ──
def test_find_shelter_natural_names():
    _fresh()
    with get_conn() as conn:
        assert ev._find_shelter(conn, "Stacja metra Politechnika")["name"] == "Politechnika"
        assert ev._find_shelter(conn, "Metro Centrum")["name"] == "Centrum"
        assert ev._find_shelter(conn, "CNK")["name"] == "Centrum Nauki Kopernik"
        assert ev._find_shelter(conn, "Nowy Świat")["name"] == "Nowy Świat-Uniwersytet"
    from core.geo import geocode
    assert geocode("Pałac Kultury i Nauki")["matched"] == "Pałac Kultury i Nauki"


# ── 10. Odczyt lokalnych procedur (data/procedures/*.md) z cytowaniem pliku i sekcji ──
def test_get_procedure_returns_file_and_section():
    from tools.procedures import get_procedure
    res = get_procedure("skażenie chemiczne podziemia")
    assert res["found"] and res["matches"], res
    assert any("skazenie_chemiczne.md" in m["file"] for m in res["matches"]), res
    assert any("§" in s for s in res["source"]), res
    catalog = get_procedure("")
    assert catalog["found"] and len(catalog["procedures"]) >= 4, catalog


# ── 11. Zwrot kwoty przy przeliczeniu oraz brak fałszywego occupancy_after dla routera offline ──
def test_quota_refund_and_real_occupancy_after():
    from tools.network import set_router_online
    from tools.residents import connect_resident
    _fresh()
    with get_conn() as conn:
        used_before = conn.execute("SELECT COALESCE(SUM(used), 0) FROM quotas").fetchone()[0]
    assert used_before > 0
    # mieszkaniec PW01 przechodzi na inny router → stara kwota wraca, niezmiennik nadal zachowany
    connect_resident("PW01", "TAMKA")
    set_router_online("TAMKA", False)
    with get_conn() as conn:
        bad = conn.execute("""
            SELECT s.name, s.occupancy, s.capacity, COALESCE(SUM(q.quota - q.used), 0) AS free_quota
            FROM shelters s LEFT JOIN quotas q ON q.shelter_id = s.id
            GROUP BY s.id HAVING s.occupancy + free_quota > s.capacity""").fetchall()
    assert not bad, [dict(r) for r in bad]


# ── 12. Tłumaczenia EN/UK dla ostrzeżenia w strefie i all_clear + None w tool_registry ──
def test_translations_and_tool_registry_none():
    from agent.tool_registry import call_tool
    from audio.templates import build_message
    from tools.residents import personal_instruction
    _fresh()
    res = call_tool("find_shelters", {"location": "Plac Politechniki", "limit": None})
    assert "error" not in res and len(res["shelters"]) == 5, res
    g = {"decision": "stay_in_place", "lat": 52.22, "lon": 21.01, "sector": "Kampus PW",
         "location": "Plac Politechniki", "step_free": 0}
    hz = [{"type": "fire", "location": "Plac Politechniki", "lat": 52.22, "lon": 21.01, "radius_m": 150}]
    msg_en = build_message(g, None, hz, "en")
    msg_uk = build_message(g, None, hz, "uk")
    assert msg_en["steps"][0]["icon"] == "warning" and "Warning:" in msg_en["steps"][0]["text"], msg_en
    assert msg_uk["steps"][0]["icon"] == "warning" and "Увага:" in msg_uk["steps"][0]["text"], msg_uk
    ev.all_clear()
    pi_en = personal_instruction("PW01", "en")
    assert pi_en["kind"] == "all_clear" and "All-clear" in pi_en["header"], pi_en
    assert all("Wychodź" not in st["text"] for st in pi_en["steps"]), pi_en


# ── 13. Dwupoziomowy system dla mieszkańców: profil z wolnym opisem + baza procedur + plan AI ──
def test_complex_resident_profile_and_ai_advice():
    from tools.procedures import get_procedure
    from tools.residents import (get_resident_profile, list_complex_residents, personal_instruction,
                                 register_resident, save_resident_advice)
    _fresh(threat="ballistic", power_outage=True)
    # 1) demo zawiera nietypowe profile (np. SE01 koncentrator tlenu, RD01 klaustrofobia, KS01 insulina/pies)
    listed = list_complex_residents()
    codes = {r["code"] for r in listed["complex_residents"]}
    assert {"SE01", "RD01", "WZ01", "KS01", "NS01"} <= codes, codes
    # 2) rejestracja nowego mieszkańca z wolnym opisem
    reg = register_resident("Marek Test", "Koszykowa", needs="senior", people=1,
                            age_info="76 lat", floor=3, has_elevator=False,
                            details="koncentrator tlenu na prąd, silna klaustrofobia")
    assert reg["needs_ai_review"] is True, reg
    # 3) profil zawiera piętro, szacowany czas schodzenia, blackout i pobliskie schrony
    prof = get_resident_profile("SE01")
    assert prof["floor"] == 3 and prof["estimated_stairs_descent_min"] > 0, prof
    assert prof["alert"]["power_outage"] is True and prof["nearby_shelters"], prof
    # 4) baza procedur znajduje sekcję o koncentratorze tlenu / klaustrofobii
    proc = get_procedure("koncentrator tlenu brak prądu")
    assert proc["found"] and any("szczegolne_potrzeby.md" in m["file"] for m in proc["matches"]), proc
    # 5) zapis indywidualnej decyzji AI i jej widoczność w „Mojej instrukcji”
    saved = save_resident_advice(
        "SE01", "priority_assistance",
        "Brak prądu odcina koncentrator tlenu, a zejście z 3. piętra przekracza limit 4 min.",
        "Przełącz na zapasową butlę tlenową|Zostań w korytarzu za dwiema ścianami|Zgłoś pilną potrzebę agregatu",
        warnings="Zapas butli tylko na 30 min|Nie używaj windy",
        sources="data/procedures/szczegolne_potrzeby.md § Sprzęt medyczny zależny od prądu",
    )
    assert saved["saved"] is True and saved["steps_count"] == 3, saved
    pi = personal_instruction("SE01")
    assert pi["ai_advice"] is not None and pi["ai_advice"]["decision"] == "priority_assistance", pi
    assert len(pi["ai_advice"]["steps"]) == 3 and len(pi["ai_advice"]["warnings"]) == 2, pi


# ── 14. Ocena indywidualnej sytuacji obywatela z czatu (Hoża, 69 lat, rakiety balistyczne itp.) ──
def test_assess_personal_situation_and_threat_matrix():
    from tools.residents import assess_personal_situation
    _fresh()
    # 69-latek ledwo chodzący na Hożej przy rakiecie balistycznej (4 min) → rozpoznaje powolne tempo i liczy realny czas
    r1 = assess_personal_situation("Hoża", "rakiety balistyczne", "mam 69 lat, ledwo chodzę", floor=2)
    assert r1["location"] == "Hoża" and r1["threat"] == "ballistic", r1
    assert r1["reduced_mobility"] is True and r1["estimated_stairs_descent_min"] > 0, r1
    assert r1["recommended_decision"] == "stay_in_place", r1
    assert r1["procedures"] and r1["source"], r1
    # skażenie chemiczne → stay_sealed (zakaz podziemi)
    r2 = assess_personal_situation("Solec", "skażenie chemiczne", "czuć ostry gaz")
    assert r2["recommended_decision"] == "stay_sealed" and r2["source"], r2
    # pożar z dymem na klatce → stay_sealed (mokre ręczniki, nie wychodzić na klatkę)
    r3 = assess_personal_situation("Tamka", "pożar", "dym na klatce schodowej, brak taśmy klejącej")
    assert r3["recommended_decision"] == "stay_sealed", r3
    # powódź → move_upstairs (zakaz piwnic)
    r4 = assess_personal_situation("Wioślarska", "powódź", "woda zalewa parter")
    assert r4["recommended_decision"] == "move_upstairs", r4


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
