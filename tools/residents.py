"""
Mieszkańcy zarejestrowani PRZED kryzysem (miejsce, liczba osób, potrzeby).
Gdy zostanie ogłoszony alarm, agent sam liczy każdemu osobistą instrukcję:
dokąd iść albo czy zostać w budynku. Mieszkaniec widzi ją w telefonie („Moja instrukcja”)
przez lokalną sieć Wi-Fi – bez internetu. Gdy sytuacja się zmienia (pożar, zamknięty schron),
instrukcja aktualizuje się sama.
"""
from datetime import datetime
import json
import random
import re
import string

from audio.templates import T, build_message, tr
from core.config import DEFAULT_UNIT, REDUCED_SPEED_MPS, WALK_SPEED_MPS
from core.db import ensure_db, get_conn
from core.geo import geocode, haversine_m, sector_of
from core.scenarios import ALL_CLEAR_STEPS, CHEMICAL_SEALED, STAY_IN_PLACE, THREATS, cite, time_budget_min
from tools.evacuation import (_NEEDS_SLOW, _NEEDS_STEP_FREE, _alert, _assign, _hazards, _release,
                              _shelters, _sync_router)
from tools.planner import plan_group, shelter_problems
from tools.procedures import get_procedure
from tools.routing import get_router

SOURCE = ["lokalna baza (data/koordynator.db) – dane mieszkańców tylko lokalnie"]
_CODE_CHARS = "".join(c for c in string.ascii_uppercase + string.digits if c not in "O0I1L")


def _new_code(conn) -> str:
    while True:
        code = "".join(random.choice(_CODE_CHARS) for _ in range(4))
        if not conn.execute("SELECT 1 FROM residents WHERE code = ?", (code,)).fetchone():
            return code


def _is_complex(r: dict) -> bool:
    """Czy mieszkaniec ma nietypowy profil (wolny opis zdrowotny/życiowy albo wysokie piętro + ograniczenia),
    którego nie wystarczą obsłużyć zwykłe checkboxy."""
    if (r.get("details") or "").strip():
        return True
    needs = r.get("needs") or ""
    if (r.get("floor") or 0) >= 2 and (_NEEDS_STEP_FREE.search(needs) or _NEEDS_SLOW.search(needs)):
        return True
    return False


def _parse_list(text: str) -> list[str]:
    if not text:
        return []
    parts = re.split(r"[\n|;]+", text)
    out = []
    for p in parts:
        clean = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", p).strip()
        if clean:
            out.append(clean)
    return out


def register_resident(name: str, location: str, needs: str = "", people: int = 1, code: str = "",
                      age_info: str = "", floor: int = 0, has_elevator: bool = False,
                      details: str = "", unit: str = DEFAULT_UNIT) -> dict:
    """Rejestruje mieszkańca przed kryzysem (standardowe pola + wolny opis do analizy przez AI).
    Zwraca kod do „Mojej instrukcji”."""
    ensure_db()
    place = geocode(location)
    with get_conn() as conn:
        code = (code or _new_code(conn)).upper()
        from core.db import nearest_router
        cur = conn.execute(
            """INSERT INTO residents (code, name, location, lat, lon, people, needs,
                                      age_info, floor, has_elevator, details, unit, router_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (code, name.strip(), place["matched"], place["lat"], place["lon"],
             max(1, int(people)), needs or None, (age_info or "").strip() or None,
             max(0, int(floor)), int(bool(has_elevator)), (details or "").strip() or None,
             (unit or DEFAULT_UNIT).strip() or DEFAULT_UNIT,
             nearest_router(conn, place["lat"], place["lon"])),
        )
        rid = cur.lastrowid
        alarm = _alert(conn)["phase"] == "alarm"
    if alarm:                                  # alarm już trwa → od razu instrukcja
        plan_residents(only_id=rid)
    from core.backup import backup
    backup("register_resident")
    return {"resident_id": rid, "code": code, "location": place["matched"],
            "unit": (unit or DEFAULT_UNIT).strip() or DEFAULT_UNIT,
            "needs_ai_review": bool((details or "").strip()), "source": SOURCE}


def plan_residents(only_id: int | None = None) -> dict:
    """Po ogłoszeniu alarmu: standardowa decyzja deterministyczna (Poziom 1) dla zarejestrowanych mieszkańców.
    Mieszkańcy z nietypowym opisem profilu (details) są dodatkowo oznaczani do analizy AI (Poziom 2)."""
    ensure_db()
    summary: dict[str, int] = {}
    complex_codes: list[str] = []
    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM residents" + (" WHERE id = ?" if only_id else ""), (only_id,) if only_id else ())]
        for r in rows:
            if r["group_id"]:                  # poprzedni przydział (np. zmiana rodzaju ataku) – zwalniamy
                old = conn.execute("SELECT * FROM groups WHERE id = ?", (r["group_id"],)).fetchone()
                if old:
                    _release(conn, dict(old))
                    conn.execute("UPDATE groups SET status = 'released' WHERE id = ?", (old["id"],))
            needs = r["needs"] or ""
            cur = conn.execute(
                """INSERT INTO groups (location, sector, lat, lon, people, needs, step_free, reduced, unit, router_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (r["location"], sector_of(r["lat"], r["lon"]), r["lat"], r["lon"], r["people"], needs,
                 int(bool(_NEEDS_STEP_FREE.search(needs))), int(bool(_NEEDS_SLOW.search(needs))),
                 r.get("unit") or DEFAULT_UNIT, r["router_id"]))
            g = dict(conn.execute("SELECT * FROM groups WHERE id = ?", (cur.lastrowid,)).fetchone())
            out = _assign(conn, g)
            conn.execute("UPDATE residents SET group_id = ?, ai_advice = NULL WHERE id = ?", (g["id"], r["id"]))
            summary[out["decision"]] = summary.get(out["decision"], 0) + 1
            if _is_complex(r):
                complex_codes.append(r["code"])
    return {"residents_planned": len(rows), "decisions": summary,
            "complex_cases_for_ai": complex_codes, "source": SOURCE}


def connect_resident(code: str, router_id: str) -> dict:
    """Telefon mieszkańca połączył się z routerem sieci kryzysowej → wiemy, gdzie jest TERAZ.
    Instrukcja jest przeliczana dla tego miejsca."""
    ensure_db()
    with get_conn() as conn:
        rt = conn.execute("SELECT * FROM routers WHERE id = ?", (router_id.upper(),)).fetchone()
        r = conn.execute("SELECT * FROM residents WHERE code = ?", (code.upper(),)).fetchone()
        if not rt or not r:
            return {"connected": False}
        if r["router_id"] == rt["id"]:
            return {"connected": True, "router": rt["id"], "changed": False}
        conn.execute("UPDATE residents SET router_id = ?, location = ?, lat = ?, lon = ? WHERE id = ?",
                     (rt["id"], rt["name"], rt["lat"], rt["lon"], r["id"]))
        alarm = _alert(conn)["phase"] == "alarm"
    if alarm:
        plan_residents(only_id=r["id"])
    return {"connected": True, "router": rt["id"], "changed": True}


def personal_instruction(code: str, language: str = "pl") -> dict:
    """Osobista instrukcja dla mieszkańca (po kodzie z rejestracji)."""
    ensure_db()
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM residents WHERE code = ?", (code.strip().upper(),)).fetchone()
        if not r:
            return {"found": False}
        r = dict(r)
        alert = _alert(conn)
        rt = conn.execute("SELECT * FROM routers WHERE id = ?", (r["router_id"],)).fetchone() \
            if r["router_id"] else None
        ai_advice = json.loads(r["ai_advice"]) if r.get("ai_advice") else None
        base = {"found": True, "code": r["code"], "name": r["name"], "location": r["location"], "people": r["people"],
                "unit": r.get("unit") or DEFAULT_UNIT,
                "router": dict(rt) if rt else None,
                "needs": r["needs"], "age_info": r.get("age_info"), "floor": r.get("floor") or 0,
                "has_elevator": bool(r.get("has_elevator")), "details": r.get("details"),
                "needs_ai_review": _is_complex(r), "ai_advice": ai_advice,
                "phase": alert["phase"], "updated": alert["updated_at"],
                "power_outage": bool(alert["power_outage"]),
                "threat": THREATS.get(alert["threat"] or "", {}).get("label")}
        if alert["phase"] == "none" or not r["group_id"]:
            return {**base, "kind": "none"}
        if alert["phase"] == "all_clear":
            t = T.get(language, T["pl"])
            steps = [{"icon": s["icon"], "text": tr(s["text"], language)} for s in ALL_CLEAR_STEPS["steps"]]
            return {**base, "kind": "all_clear", "header": t["all_clear_header"],
                    "steps": steps, "sources": ALL_CLEAR_STEPS["sources"],
                    "hazards": _hazards(conn)}
        g = dict(conn.execute("SELECT * FROM groups WHERE id = ?", (r["group_id"],)).fetchone())
        shelter = conn.execute("SELECT * FROM shelters WHERE id = ?", (g["shelter_id"],)).fetchone() \
            if g["shelter_id"] else None
        hazards = _hazards(conn)
    msg = build_message(g, dict(shelter) if shelter else None, hazards, language)
    from core.scenarios import CHEMICAL_SEALED, STAY_IN_PLACE, cite
    sources = (cite("psp_air", section="rozdz. 3–4") + ["trasa: OpenStreetMap (graf offline)"]
               if g["decision"] == "shelter" else
               (CHEMICAL_SEALED if g["decision"] == "stay_sealed" else STAY_IN_PLACE)["sources"])
    return {**base, "kind": msg["kind"], "decision": g["decision"], "header": msg["header"],
            "steps": msg["steps"], "reason": g["reason"],
            "shelter": dict(shelter) if shelter else None, "walk_min": g["walk_min"],
            "route": json.loads(g["route"] or "[]"), "group_lat": g["lat"], "group_lon": g["lon"],
            "hazards": hazards, "sources": sources}


# ── Narzędzia agenta AI dla nietypowych przypadków mieszkańców (Poziom 2) ──
def list_complex_residents() -> dict:
    """Lista zarejestrowanych mieszkańców z nietypowym profilem (wolny opis chorób, leków,
    sprzętu na prąd, klaustrofobii, wyższego piętra bez windy), wymagających indywidualnej oceny AI."""
    ensure_db()
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT r.*, g.decision AS std_decision, s.name AS std_shelter, g.walk_min
               FROM residents r
               LEFT JOIN groups g ON g.id = r.group_id
               LEFT JOIN shelters s ON s.id = g.shelter_id
               ORDER BY r.id"""
        ).fetchall()
    out = []
    for r in rows:
        rd = dict(r)
        if not _is_complex(rd):
            continue
        out.append({
            "code": rd["code"], "name": rd["name"], "location": rd["location"],
            "people": rd["people"], "age_info": rd.get("age_info"),
            "floor": rd.get("floor") or 0, "has_elevator": bool(rd.get("has_elevator")),
            "needs": rd.get("needs"), "details": rd.get("details"),
            "standard_plan": {"decision": rd.get("std_decision"), "shelter": rd.get("std_shelter"),
                              "walk_min": rd.get("walk_min")},
            "has_ai_advice": bool(rd.get("ai_advice")),
        })
    return {"complex_residents": out, "count": len(out), "source": SOURCE}


def get_resident_profile(code: str) -> dict:
    """Pobiera pełny profil mieszkańca (w tym wolny opis chorób, sprzętu medycznego, piętra i rodziny),
    jego standardowy plan deterministyczny, stan alarmu oraz pobliskie schrony – do indywidualnej decyzji AI.

    Args:
        code: kod rejestracyjny podany WYRAŹNIE przez użytkownika (nie wymyślaj kodu, jeśli go nie podano)
    """
    ensure_db()
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM residents WHERE code = ?", (code.strip().upper(),)).fetchone()
        if not r:
            raise ValueError(f"Nie znaleziono mieszkańca o kodzie „{code}”.")
        r = dict(r)
        alert = _alert(conn)
        hazards = _hazards(conn)
        std = None
        if r["group_id"]:
            g = conn.execute(
                """SELECT g.*, s.name AS shelter_name, s.kind AS shelter_kind, s.step_free AS shelter_step_free,
                          s.needs_power AS shelter_needs_power
                   FROM groups g LEFT JOIN shelters s ON s.id = g.shelter_id WHERE g.id = ?""",
                (r["group_id"],),
            ).fetchone()
            if g:
                std = {"decision": g["decision"], "shelter": g["shelter_name"], "shelter_kind": g["shelter_kind"],
                       "walk_min": g["walk_min"], "reason": g["reason"]}
        shelters = sorted((dict(s) for s in conn.execute("SELECT * FROM shelters WHERE type != 'open_space'")),
                          key=lambda s: haversine_m(r["lat"], r["lon"], s["lat"], s["lon"]))[:5]
        nearby = []
        for s in shelters:
            probs = shelter_problems(s, {"people": r["people"], "step_free": bool(_NEEDS_STEP_FREE.search(r["needs"] or ""))},
                                     alert["threat"], hazards, bool(alert["power_outage"]))
            nearby.append({
                "name": s["name"], "type": s["type"], "kind": s["kind"],
                "distance_m": round(haversine_m(r["lat"], r["lon"], s["lat"], s["lon"])),
                "free": s["capacity"] - s["occupancy"], "status": s["status"],
                "step_free": bool(s["step_free"]), "needs_power": bool(s["needs_power"]),
                "problems": probs,
            })
    floor = r.get("floor") or 0
    reduced = bool(_NEEDS_SLOW.search((r.get("needs") or "") + " " + (r.get("details") or "")))
    stair_min = round(floor * (1.2 if reduced else 0.4), 1) if floor > 0 else 0.0
    proc_query = " ".join(x for x in (alert.get("threat") or "", "brak prądu" if alert.get("power_outage") else "",
                                      r.get("needs") or "", r.get("details") or "") if x)
    procs = get_procedure(proc_query) if proc_query.strip() else {"matches": [], "source": []}
    all_sources = list(dict.fromkeys(SOURCE + (procs.get("source") or [])))
    return {
        "code": r["code"], "name": r["name"], "location": r["location"], "people": r["people"],
        "age_info": r.get("age_info"), "floor": floor, "has_elevator": bool(r.get("has_elevator")),
        "estimated_stairs_descent_min": stair_min,
        "needs": r.get("needs"), "details": r.get("details"),
        "needs_ai_review": _is_complex(r),
        "alert": {"phase": alert["phase"], "threat": alert["threat"],
                  "threat_label": THREATS.get(alert["threat"] or "", {}).get("label"),
                  "time_budget_min": time_budget_min(alert["threat"]) if alert["threat"] else None,
                  "power_outage": bool(alert["power_outage"])},
        "active_hazards": [{"type": h["type"], "location": h["location"], "radius_m": h["radius_m"]} for h in hazards],
        "standard_deterministic_plan": std,
        "nearby_shelters": nearby,
        "relevant_procedures": procs.get("matches", []),
        "existing_ai_advice": json.loads(r["ai_advice"]) if r.get("ai_advice") else None,
        "next": "Zapisz konkretny, spersonalizowany plan przez save_resident_advice i podaj źródła z pola source.",
        "source": all_sources,
    }


_THREAT_ALIASES = [
    ("balist", "ballistic"), ("manewruj", "cruise"), ("nalot", "cruise"), ("dron", "drone"),
    ("chem", "chemical"), ("gaz", "chemical"), ("cystern", "chemical"), ("truj", "chemical"),
    ("radiac", "radiation"), ("promien", "radiation"), ("atom", "radiation"), ("jądr", "radiation"),
    ("ostrza", "shelling"), ("wybuch", "shelling"),
    ("dym", "fire_building"), ("pożar", "fire_building"), ("pozar", "fire_building"), ("pali", "fire_building"),
    ("zawal", "fire_building"), ("powód", "flood"), ("powod", "flood"), ("zala", "flood"),
    ("prąd", "blackout"), ("prad", "blackout"), ("blackout", "blackout"),
]


def _norm_threat(raw: str) -> str:
    t = (raw or "").strip().lower()
    if t in ("ballistic", "cruise", "drone", "chemical", "radiation", "shelling",
             "fire_building", "flood", "blackout"):
        return t
    for needle, code in _THREAT_ALIASES:
        if needle in t:
            return code
    return "cruise"


def assess_personal_situation(location: str, threat: str, situation: str = "",
                              floor: int = 0, has_elevator: bool = False,
                              power_outage: bool = False, unit: str = DEFAULT_UNIT) -> dict:
    """Ocenia konkretną, indywidualną sytuację mieszkańca pytającego o siebie (bez podawania kodu rejestracji):
    liczy realny czas zejścia z piętra i marszu po grafie OSM (uwzględniając wolne tempo/wózek),
    porównuje z limitem czasu dla zagrożenia i dołącza pasujące sekcje procedur ze źródłami.

    Args:
        location: ulica lub miejsce, gdzie znajduje się osoba (w mianowniku), np. "Hoża", "Tamka"
        threat: rodzaj zagrożenia: "ballistic", "cruise", "drone", "chemical", "radiation",
            "shelling", "fire_building", "flood" albo "blackout"
        situation: opis osoby i sytuacji z wiadomości użytkownika, np. wiek, mobilność, choroby, dym, leki
        floor: piętro (0 jeśli parter lub nie podano)
        has_elevator: true, jeśli w budynku jest winda
        power_outage: true, jeśli nie ma prądu
    """
    ensure_db()
    th = _norm_threat(threat)
    place = geocode(location)
    sit = (situation or "").strip()
    step_free = bool(_NEEDS_STEP_FREE.search(sit))
    reduced = bool(_NEEDS_SLOW.search(sit))
    speed = REDUCED_SPEED_MPS if reduced else WALK_SPEED_MPS
    fl = max(0, int(floor or 0))
    stair_min = round(fl * (1.2 if reduced else 0.4), 1) if fl > 0 else 0.0

    # Zagrożenia bez kierowania do podziemi / schronów (albo wymagające specyficznej akcji)
    non_shelter_map = {
        "chemical": ("stay_sealed", "Skażenie chemiczne – ZAKAZ wychodzenia i ZAKAZ podziemi/piwnic; uszczelnij pomieszczenie i przejdź wyżej.",
                     CHEMICAL_SEALED["steps"], "skażenie chemiczne podziemia " + sit),
        "radiation": ("stay_sealed", "Zagrożenie radiacyjne – zostań w budynku za grubymi ścianami, uszczelnij okna i wentylację.",
                      CHEMICAL_SEALED["steps"], "zagrożenie radiacyjne opad " + sit),
        "shelling": ("stay_in_place", "Ostrzał/wybuchy już w trakcie – nie wychodź na otwartą ulicę, natychmiast ukryj się za dwiema ścianami.",
                     STAY_IN_PLACE["steps"], "ostrzał wybuchy otwarty teren dwie ściany " + sit),
        "flood": ("move_upstairs", "Powódź/zalanie – ZAKAZ piwnic i garaży podziemnych; przejdź na wyższe piętra lub suchy teren.",
                  [{"text": "Nie schodź do piwnic ani garaży podziemnych."},
                   {"text": "Przenieś się na wyższe piętro lub ewakuuj na wyżej położony teren."}],
                  "powódź zalanie " + sit),
        "blackout": ("stay_in_place", "Sam brak prądu nie wymaga ewakuacji (wyjątek: sprzęt medyczny na prąd – przejdź na baterię/butlę i wezwij pomoc).",
                     [{"text": "Zostań w mieszkaniu i oszczędzaj baterię telefonu."},
                      {"text": "Jeśli używasz koncentratora tlenu lub respiratora – przełącz na zasilanie awaryjne/butlę i zgłoś priorytetową pomoc."}],
                     "brak prądu blackout koncentrator tlenu " + sit),
        "fire_building": ("stay_sealed" if re.search(r"dym|odcięt|klatk", sit, re.I) else "evacuate_outside",
                          "Pożar/dym w budynku: jeśli klatka zadymiona – zostań w mieszkaniu i uszczelnij drzwi mokrymi ręcznikami; inaczej natychmiast wyjdź schodami na zewnątrz.",
                          [{"text": "Nie używaj windy."},
                           {"text": "Jeśli klatka jest zadymiona: zamknij drzwi, uszczelnij mokrymi ręcznikami, przejdź do pokoju po przeciwnej stronie."},
                           {"text": "Jeśli droga ucieczki jest wolna od dymu: natychmiast opuść budynek schodami i oddal się."}],
                          "pożar budynku dym klatka " + sit),
    }

    if th in non_shelter_map:
        dec, reason, base_steps, pq = non_shelter_map[th]
        procs = get_procedure(pq)
        sources = list(dict.fromkeys((procs.get("source") or []) + cite("psp_air", section="rozdz. 3–7")))
        esc_route: list[list[float]] = []
        esc_nodes: list[str] = []
        esc_streets: list[str] = []
        esc_target = None
        esc_walk = 0.0
        # Jeśli decyzją jest EWAKUACJA NA ZEWNĄTRZ (np. pożar w budynku bez dymu na klatce) → wyznacz trasę ucieczki na mapie!
        if dec == "evacuate_outside":
            with get_conn() as conn:
                _sync_router(conn)
                hz_all = _hazards(conn)
            router = get_router()
            # upewnij się, że wokół miejsca pożaru jest strefa min. 150 m do opuszczenia
            local_hz = list(hz_all)
            if not any(h["type"] == "fire" and haversine_m(place["lat"], place["lon"], h["lat"], h["lon"]) <= h["radius_m"]
                       for h in local_hz):
                local_hz.append({"id": "_local_fire", "type": "fire", "location": place["matched"],
                                 "lat": place["lat"], "lon": place["lon"], "radius_m": 150})
                router.set_hazards(local_hz)
            esc = router.escape_route_outside(place["lat"], place["lon"], local_hz, speed=speed, step_free=step_free)
            if esc:
                esc_nodes, (elat, elon), esc_walk = esc
                esc_route = router.path_coords(esc_nodes, step=1)
                esc_streets = router.path_streets(esc_nodes)[:5]
                esc_target = {"id": None, "name": "Bezpieczny punkt zbiórki (poza strefą pożaru)",
                              "kind": "safe_point", "lat": elat, "lon": elon}
                if esc_streets:
                    base_steps = list(base_steps) + [
                        f"Oddal się poza strefę pożaru ulicami: {', '.join(esc_streets)} (ok. {max(1, round(esc_walk))} min)."
                    ]
        with get_conn() as conn:
            cur = conn.execute(
                """INSERT INTO groups (location, sector, lat, lon, people, needs, step_free, reduced,
                                       decision, shelter_id, walk_min, route, route_nodes, streets, reason, status, unit)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, 'assigned', ?)""",
                (place["matched"], sector_of(place["lat"], place["lon"]), place["lat"], place["lon"],
                 sit or None, int(step_free), int(reduced), dec, esc_walk,
                 json.dumps(esc_route), json.dumps(esc_nodes),
                 json.dumps(esc_streets, ensure_ascii=False), reason, unit or DEFAULT_UNIT),
            )
            gid = cur.lastrowid
        return {
            "group_id": gid, "location": place["matched"], "lat": place["lat"], "lon": place["lon"],
            "threat": th, "situation": sit, "recommended_decision": dec, "reason": reason,
            "shelter": esc_target, "route": esc_route, "streets": esc_streets, "walk_min": esc_walk,
            "base_steps": [s["text"] if isinstance(s, dict) else s for s in base_steps],
            "procedures": procs.get("matches", []),
            "source": sources,
        }

    # Zagrożenia z powietrza (ballistic / cruise / drone) – realne obliczenia na grafie OSM
    budget = time_budget_min(th)
    with get_conn() as conn:
        _sync_router(conn)
        hazards = _hazards(conn)
        shelters = _shelters(conn)
    router = get_router()
    src = router.nearest_node(place["lat"], place["lon"])
    group = {"lat": place["lat"], "lon": place["lon"], "people": 1,
             "step_free": int(step_free), "reduced": int(reduced)}
    plan = plan_group(router, group, shelters, th, hazards, bool(power_outage))

    # policz też najbliższe 3 schrony (nawet jeśli przekraczają limit czasu) – żeby AI miało konkretne liczby!
    _, paths_wide = router.reachable(src, speed, step_free, max(budget * 60 * 3, 1800),
                                     exit_from=router.hazards_at(place["lat"], place["lon"], hazards))
    closest = []
    for s in shelters:
        if s["type"] == "open_space" or s["node"] not in paths_wide:
            continue
        p_nodes = paths_wide[s["node"]]
        dist_m = round(router.path_length_m(p_nodes))
        walk_m = round(dist_m / speed / 60, 1)
        total_m = round(walk_m + stair_min, 1)
        probs = shelter_problems(s, group, th, hazards, bool(power_outage))
        if total_m > budget:
            probs = probs + [f"za daleko: {total_m} min (marsz {walk_m} min + schody {stair_min} min > limit {budget} min)"]
        closest.append({
            "name": s["name"], "kind": s["kind"], "distance_m": dist_m,
            "walk_min": walk_m, "total_time_min": total_m,
            "streets": router.path_streets(p_nodes)[:5],
            "step_free": bool(s["step_free"]), "needs_power": bool(s["needs_power"]),
            "fits_in_time": total_m <= budget and not probs, "problems": probs,
        })
    closest.sort(key=lambda x: x["total_time_min"])
    top3 = closest[:3]

    # Sprawdź, czy czas łączny (marsz + schody) mieści się w limicie oraz czy w opisie jest konflikt (np. dym na klatce)
    smoke_conflict = bool(re.search(r"dym.*klatk|klatk.*dym|pożar.*klatk", sit, re.I))
    best_walk = plan.get("walk_min") or 0
    total_best = round(best_walk + stair_min, 1)
    chosen_shelter = None
    chosen_route: list[list[float]] = []
    chosen_nodes: list[str] = []
    chosen_streets: list[str] = []
    if plan["decision"] == "shelter" and not smoke_conflict and total_best <= budget:
        s = plan["shelter"]
        chosen_shelter = {"id": s["id"], "name": s["name"], "kind": s["kind"], "lat": s["lat"], "lon": s["lon"]}
        chosen_nodes = plan["path"]
        chosen_route = router.path_coords(chosen_nodes, step=1)
        chosen_streets = router.path_streets(chosen_nodes)[:5]
        dec = "shelter"
        reason = (f"Zdążysz dotrzeć do „{s['name']}”: marsz {best_walk} min"
                  + (f" + schody {stair_min} min = {total_best} min" if stair_min else "")
                  + f" (limit dla {THREATS[th]['label']}: {budget} min). Trasa: {', '.join(chosen_streets) or 'najkrótsza bezpieczna droga'}.")
        base_steps = [
            "Zabierz tylko najpotrzebniejsze rzeczy pod ręką (dokumenty, leki, telefon).",
            f"Idź pieszo: {', '.join(chosen_streets)}." if chosen_streets else "Idź pieszo najkrótszą bezpieczną drogą.",
            f"Wejdź do schronienia: {s['name']} (ok. {total_best} min). Nie korzystaj z windy.",
        ]
    else:
        dec = "stay_sealed" if (plan["decision"] == "stay_sealed" or smoke_conflict) else "stay_in_place"
        nearest_txt = (f" Najbliższe schronienie „{top3[0]['name']}” ({top3[0]['distance_m']} m) wymagałoby ok. "
                       f"{top3[0]['total_time_min']} min przy tempie {speed} m/s (limit: {budget} min)."
                       if top3 else "")
        reason = (f"ZOSTAŃ W BUDYNKU – nie zdążysz bezpiecznie dotrzeć do schronu w limicie {budget} min "
                  f"({THREATS[th]['label']}).{nearest_txt}"
                  + (" Dodatkowy konflikt: dym/pożar na klatce schodowej blokuje wyjście." if smoke_conflict else ""))
        base_steps = [st["text"] for st in (CHEMICAL_SEALED if dec == "stay_sealed" else STAY_IN_PLACE)["steps"]]

    # Zapisz trasę / pozycję na wspólnej mapie (groups), żeby zmiany i kierunki były widoczne w czasie rzeczywistym
    from tools.evacuation import _save_load
    with get_conn() as conn:
        sh_id = chosen_shelter["id"] if chosen_shelter else None
        if sh_id:
            sh_row = conn.execute("SELECT occupancy, capacity FROM shelters WHERE id = ?", (sh_id,)).fetchone()
            if sh_row and sh_row["occupancy"] < sh_row["capacity"]:
                conn.execute("UPDATE shelters SET occupancy = occupancy + 1 WHERE id = ?", (sh_id,))
                if chosen_nodes:
                    router.add_load(chosen_nodes, 1)
                    _save_load(conn, chosen_nodes, 1)
        cur = conn.execute(
            """INSERT INTO groups (location, sector, lat, lon, people, needs, step_free, reduced,
                                   decision, shelter_id, walk_min, route, route_nodes, streets, reason, status, unit)
               VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'assigned', ?)""",
            (place["matched"], sector_of(place["lat"], place["lon"]), place["lat"], place["lon"],
             sit or None, int(step_free), int(reduced), dec, sh_id,
             total_best if chosen_shelter else 0,
             json.dumps(chosen_route), json.dumps(chosen_nodes),
             json.dumps(chosen_streets, ensure_ascii=False), reason, unit or DEFAULT_UNIT),
        )
        gid = cur.lastrowid

    pq = f"{THREATS[th]['label']} {sit} " + ("brak prądu " if power_outage else "") + ("zostań w budynku dwie ściany" if dec != "shelter" else "")
    procs = get_procedure(pq)
    sources = list(dict.fromkeys(
        (procs.get("source") or [])
        + ["lokalna baza schronów (data/koordynator.db)", "trasa: OpenStreetMap (graf offline)"]
        + cite("psp_air", section="rozdz. 3–4")
    ))
    return {
        "group_id": gid, "location": place["matched"], "lat": place["lat"], "lon": place["lon"],
        "threat": th, "threat_label": THREATS[th]["label"],
        "time_budget_min": budget, "power_outage": bool(power_outage),
        "person_speed_mps": speed, "reduced_mobility": reduced, "needs_step_free": step_free,
        "floor": fl, "estimated_stairs_descent_min": stair_min, "situation": sit,
        "recommended_decision": dec, "reason": reason,
        "shelter": chosen_shelter, "walk_min": total_best if chosen_shelter else 0,
        "route": chosen_route, "streets": chosen_streets,
        "base_steps": base_steps,
        "nearest_shelters_checked": top3,
        "procedures": procs.get("matches", []),
        "source": sources,
    }


def submit_pending_report(location: str, threat_type: str, description: str = "",
                          reporter_code: str = "", unit: str = DEFAULT_UNIT) -> dict:
    """Zapisuje zgłoszenie mieszkańca do kolejki weryfikacji administratora (bez natychmiastowej zmiany
    alarmu czy mapy dla innych osób)."""
    ensure_db()
    place = geocode(location)
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO pending_reports (unit, reporter_code, location, threat_type, description, status)
               VALUES (?, ?, ?, ?, ?, 'pending')""",
            ((unit or DEFAULT_UNIT).strip() or DEFAULT_UNIT, (reporter_code or "").strip().upper() or None,
             place["matched"], threat_type, (description or "").strip() or None),
        )
        rid = cur.lastrowid
    return {"report_id": rid, "status": "pending", "location": place["matched"],
            "threat_type": threat_type, "unit": unit or DEFAULT_UNIT, "source": SOURCE}


def resolve_pending_report(report_id: int, approve: bool) -> dict:
    """Zatwierdza lub odrzuca zgłoszenie mieszkańca (wywoływane wyłącznie przez zalogowanego administratora)."""
    ensure_db()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM pending_reports WHERE id = ?", (int(report_id),)).fetchone()
        if not row:
            raise ValueError(f"Brak zgłoszenia nr {report_id}.")
        row = dict(row)
        if not approve:
            conn.execute("UPDATE pending_reports SET status = 'rejected' WHERE id = ?", (row["id"],))
            return {"report_id": row["id"], "status": "rejected"}
        conn.execute("UPDATE pending_reports SET status = 'approved' WHERE id = ?", (row["id"],))

    from core.scenarios import HAZARDS
    from tools.evacuation import add_hazard, set_threat
    th = row["threat_type"]
    result = {}
    if th in ("ballistic", "cruise", "drone"):
        with get_conn() as conn:
            phase = _alert(conn)["phase"]
        if phase != "alarm":
            set_threat(th, False)
        result = add_hazard("strike", row["location"], 200,
                            row.get("description") or f"zatwierdzone zgłoszenie ({th})")
    elif th in HAZARDS:
        result = add_hazard(th, row["location"], 0, row.get("description") or f"zatwierdzone zgłoszenie ({th})")
    return {"report_id": row["id"], "status": "approved", "result": result}


def save_resident_advice(code: str, decision: str, summary: str, steps: str,
                         warnings: str = "", sources: str = "") -> dict:
    """Zapisuje spersonalizowaną instrukcję od lokalnego agenta AI dla mieszkańca z nietypowym profilem.
    Instrukcja pojawia się natychmiast w telefonie mieszkańca („Moja instrukcja”).

    Args:
        code: kod mieszkańca z rejestracji, np. "SE01"
        decision: "shelter" (idź do wskazanego schronu), "stay_in_place" (zostań w budynku),
            "stay_sealed" (zostań i uszczelnij) albo "priority_assistance" (zostań + pilna pomoc/agregat)
        summary: 1-2 zdania wyjaśnienia, dlaczego podjęto tę indywidualną decyzję dla tego profilu
        steps: konkretne kroki dla mieszkańca oddzielone znakiem "|" lub nową linią
        warnings: krytyczne ostrzeżenia (np. brak prądu dla koncentratora, dym na klatce) oddzielone "|"
        sources: źródła (pliki i sekcje z get_procedure) oddzielone "|"
    """
    allowed = {"shelter", "stay_in_place", "stay_sealed", "priority_assistance"}
    if decision not in allowed:
        raise ValueError(f"Nieznana decyzja „{decision}”. Dozwolone: {', '.join(sorted(allowed))}.")
    ensure_db()
    payload = {
        "decision": decision,
        "summary": (summary or "").strip(),
        "steps": _parse_list(steps),
        "warnings": _parse_list(warnings),
        "sources": _parse_list(sources) or SOURCE,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if not payload["steps"]:
        raise ValueError("Podaj przynajmniej jeden krok instrukcji w argumencie steps.")
    with get_conn() as conn:
        cur = conn.execute("UPDATE residents SET ai_advice = ? WHERE code = ?",
                           (json.dumps(payload, ensure_ascii=False), code.strip().upper()))
        if cur.rowcount == 0:
            raise ValueError(f"Nie znaleziono mieszkańca o kodzie „{code}”.")
    return {"saved": True, "code": code.strip().upper(), "decision": decision,
            "summary": payload["summary"], "steps_count": len(payload["steps"]),
            "source": payload["sources"]}
