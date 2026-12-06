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


# ── 5. Przekierowanie po zamknięciu schronu zwalnia jego obłożenie i nie przepełnia innych ──
def test_replan_releases_occupancy_cleanly():
    _fresh()
    res = ev.evacuate_group("Plac Politechniki", 120)
    old_shelter = res["groups"][0]["shelter"]
    ev.report_shelter_status(old_shelter, "closed", "test blokady")
    with get_conn() as conn:
        over = conn.execute("SELECT name, occupancy, capacity FROM shelters WHERE occupancy > capacity OR occupancy < 0").fetchall()
        old_occ = conn.execute("SELECT occupancy FROM shelters WHERE name = ?", (old_shelter,)).fetchone()["occupancy"]
    assert not over, [dict(r) for r in over]
    assert old_occ == 0, f"zamknięty schron nadal ma {old_occ} przypisanych osób"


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


# ── 11. Zgłoszenie zagrożenia przez użytkownika przelicza trasę i zmienia sygnaturę mapy ──
def test_user_hazard_triggers_live_reroute_and_fingerprint():
    from core.db import db_fingerprint
    from tools.residents import assess_personal_situation
    _fresh()
    fp0 = db_fingerprint()
    res = assess_personal_situation("Tamka", "drone", "zdrowa osoba")
    fp1 = db_fingerprint()
    assert fp1 != fp0 and res["group_id"] and res["shelter"] and len(res["route"]) >= 2, res
    ev.add_hazard("chemical", "Solec", 400, "test")
    fp2 = db_fingerprint()
    assert fp2 != fp1
    with get_conn() as conn:
        g = dict(conn.execute("SELECT decision, shelter_id FROM groups WHERE id = ?", (res["group_id"],)).fetchone())
    assert g["decision"] == "stay_sealed" and g["shelter_id"] is None, g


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


# ── 15. Geometria tras: żaden odcinek trasy NIE przechodzi przez koło pożaru/gazu + trasa ucieczki z pożaru ──
def test_no_route_segment_clips_fire_or_gas_and_fire_escape_route():
    from core.geo import haversine_m
    from tools.residents import assess_personal_situation
    from tools.routing import _point_to_segment_m
    _fresh(threat="drone")
    # dodaj pożar i skażenie chemiczne na środku obszaru
    ev.add_hazard("fire", "Koszykowa", 180, "pożar test")
    ev.add_hazard("chemical", "Solec", 350, "wyciek gazu test")
    for place in ["Plac Politechniki", "Nowowiejska", "Plac Konstytucji", "Hoża", "Nowy Świat", "Tamka"]:
        ev.evacuate_group(place, 50)
    with get_conn() as conn:
        hazards = [dict(r) for r in conn.execute("SELECT * FROM hazards WHERE active = 1")]
        for g in conn.execute("SELECT * FROM groups WHERE status = 'assigned' AND route != '[]'"):
            pts = json.loads(g["route"])
            start_lat, start_lon = pts[0]
            for (lat1, lon1), (lat2, lon2) in zip(pts, pts[1:]):
                for h in hazards:
                    # jeśli grupa nie startowała w pożarze (a w gazie nigdy nie może iść), żaden odcinek nie może przeciąć koła!
                    if h["type"] != "chemical" and haversine_m(start_lat, start_lon, h["lat"], h["lon"]) <= h["radius_m"]:
                        continue
                    d = _point_to_segment_m(h["lat"], h["lon"], lat1, lon1, lat2, lon2)
                    assert d > h["radius_m"] - 1.0, (
                        f"Trasa grupy {g['id']} ({g['location']}) przecina {h['type']} ({h['location']}): "
                        f"d={d:.1f} m <= r={h['radius_m']} m"
                    )
    # ewakuacja z pożaru budynku (bez dymu na klatce) wyznacza konkretną trasę ucieczki POZA koło pożaru
    esc = assess_personal_situation("Koszykowa", "pożar", "pali się parter, schody wolne")
    assert esc["recommended_decision"] == "evacuate_outside", esc
    assert esc["route"] and len(esc["route"]) >= 2 and esc["shelter"], esc
    end_lat, end_lon = esc["route"][-1]
    assert all(haversine_m(end_lat, end_lon, h["lat"], h["lon"]) > h["radius_m"] for h in hazards), esc


# ── 16. Zgoda operatora, brak mutacji os.environ, kolejka zgłoszeń, ACL mieszkańca i ścisły geokoder ──
def test_security_approvals_pending_reports_and_geocoder():
    from core.geo import geocode
    from core.runtime import scoped_approver
    from tools.contracts import USER_TOOL_NAMES
    from tools.residents import resolve_pending_report, submit_pending_report
    _fresh()
    # 1) Bez zgody operatora set_threat i add_hazard są blokowane (nie zmieniają bazy!)
    with scoped_approver(lambda t, d: False):
        r_al = ev.set_threat("ballistic")
        assert r_al.get("approved") is False, r_al
        r_hz = ev.add_hazard("fire", "Tamka", 150, "niezatwierdzone")
        assert r_hz.get("approved") is False, r_hz
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM hazards").fetchone()[0] == 0
    # 2) Mieszkaniec wysyła zgłoszenie do kolejki (pending_reports) – dopóki admin nie zatwierdzi, mapa się nie zmienia
    rep = submit_pending_report("Tamka", "fire", "dym z budynku", reporter_code="PW01", unit="Kampus PW")
    assert rep["status"] == "pending"
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM hazards").fetchone()[0] == 0
    with scoped_approver(lambda t, d: True):
        resolved = resolve_pending_report(rep["report_id"], approve=True)
    assert resolved["status"] == "approved"
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM hazards WHERE location = 'Tamka'").fetchone()[0] == 1
    # 3) Publiczny zestaw narzędzi mieszkańca nie zawiera żadnych narzędzi operatorskich
    for forbidden in ("set_threat", "all_clear", "add_hazard", "broadcast_alert", "evacuate_group", "find_person"):
        assert forbidden not in USER_TOOL_NAMES
    # 4) Geokoder: Pole Mokotowskie dokładnie, a nieistniejące / spoza obszaru rzucają ValueError
    assert geocode("Pole Mokotowskie")["matched"] == "Pole Mokotowskie"
    for bad_addr in ("Wilanów", "Park Skaryszewski", "Ulica Zmyślona"):
        try:
            hit = geocode(bad_addr)
            raise AssertionError(f"Błędne dopasowanie {bad_addr} -> {hit}")
        except ValueError:
            pass


# ── 17. Mapa 100% offline: generuje pełny graf ulic i ZERO zewnętrznych URL-i (http/https) ──
def test_offline_map_has_zero_external_urls():
    from ui.offline_map import build_offline_map_html
    html_out = build_offline_map_html(
        hazards=[{"lat": 52.222, "lon": 21.011, "radius_m": 150, "color": "#e63946",
                  "fill": "#e639464d", "icon": "🔥", "label": "Pożar"}],
        shelters=[{"lat": 52.2186, "lon": 21.0153, "name": "Politechnika", "kind": "metro",
                   "color": "#16a34a", "tooltip": "Politechnika"}],
        routes=[{"points": [[52.220, 21.011], [52.219, 21.015]], "color": "#0077b6", "tooltip": "Trasa"}],
        markers=[{"lat": 52.220, "lon": 21.011, "text": "🚶 START", "bg": "#0077b6", "tooltip": "Start"}],
    )
    assert "<canvas" in html_out and len(html_out) > 50_000
    assert "http://" not in html_out and "https://" not in html_out, "Mapa zawiera zewnętrzny URL!"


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
