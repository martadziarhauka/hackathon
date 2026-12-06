"""
Narzędzia agenta: stan alarmu, strefy zagrożenia, schrony, grupy i ewakuacja.
Każda funkcja zapisuje stan w bazie SQLite i zwraca słownik z kluczem "source".
"""
import difflib
import json
import re

from core.config import DEFAULT_UNIT, RELEASE_WAVE_MIN
from core.db import ensure_db, get_conn
from core.geo import geocode, haversine_m, normalize, sector_of
from core.scenarios import (ALL_CLEAR_STEPS, HAZARDS, THREATS, WHAT_TO_TAKE, cite)
from tools.planner import in_chemical_influence, plan_group, shelter_problems
from tools.routing import get_router

DB_SOURCE = "lokalna baza (data/koordynator.db)"


# ── Pomocnicze ────────────────────────────────────────────────────────────
def _alert(conn) -> dict:
    r = conn.execute("SELECT * FROM alert_state WHERE id = 1").fetchone()
    return dict(r) if r else {"threat": None, "phase": "none", "power_outage": 0}


def _hazards(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM hazards WHERE active = 1")]


def _shelters(conn) -> list[dict]:
    router = get_router()
    out = []
    for r in conn.execute("SELECT * FROM shelters ORDER BY id"):
        s = dict(r)
        s["node"] = router.nearest_node(s["lat"], s["lon"])
        out.append(s)
    return out


def _sync_router(conn) -> None:
    """Przenosi strefy zagrożenia i aktualne obciążenie odcinków z bazy do routera."""
    router = get_router()
    router.set_hazards(_hazards(conn))
    router.load = {(r["u"], r["v"]): r["people"] for r in conn.execute("SELECT * FROM edge_load")}


def _save_load(conn, path: list[str], people: int) -> None:
    for u, v in zip(path, path[1:]):
        conn.execute("""INSERT INTO edge_load (u, v, people) VALUES (?, ?, ?)
                        ON CONFLICT(u, v) DO UPDATE SET people = MAX(0, people + excluded.people)""",
                     (u, v, people))


_SHELTER_PREFIX = re.compile(
    r"^(stacja\s+metra|stacja|metro|m1|m2|schron|ukrycie|gara[żz]\s+podziemny|gara[żz]|parking\s+podziemny|parking)\s+",
    re.I,
)
_SHELTER_ALIASES = {
    "cnk": "centrum nauki kopernik",
    "kopernik": "centrum nauki kopernik",
    "pw": "politechnika",
    "nowy swiat": "nowy swiat-uniwersytet",
    "uniwersytet": "nowy swiat-uniwersytet",
}


def _clean_shelter_query(name: str) -> str:
    s = (name or "").strip().strip(".,;:!?\"'„”")
    for _ in range(2):
        s = _SHELTER_PREFIX.sub("", s).strip()
    norm = normalize(s)
    return _SHELTER_ALIASES.get(norm, norm)


def _find_shelter(conn, name: str) -> dict:
    rows = [dict(r) for r in conn.execute("SELECT * FROM shelters")]
    q_raw = (name or "").strip().lower()
    for r in rows:
        if r["name"].lower() == q_raw:
            return r
    q = _clean_shelter_query(name)
    by_norm = {normalize(r["name"]): r for r in rows}
    if q in by_norm:
        return by_norm[q]
    # dopasowanie po nazwie schronu (np. „Nowy Świat” → „Nowy Świat-Uniwersytet”, „Metro Centrum” → „Centrum”)
    if q:
        substr = [r for k, r in by_norm.items() if q in k or k in q]
        if substr:
            # preferuj metro/schrony nad parkami oraz najkrótszą dopasowaną nazwę
            substr.sort(key=lambda r: (r["type"] == "open_space", len(r["name"])))
            return substr[0]
        close = difflib.get_close_matches(q, list(by_norm), n=1, cutoff=0.72)
        if close:
            return by_norm[close[0]]
    hit = geocode(name)
    for r in rows:
        if r["name"] == hit["matched"]:
            return r
    near = min(rows, key=lambda r: haversine_m(r["lat"], r["lon"], hit["lat"], hit["lon"]))
    if haversine_m(near["lat"], near["lon"], hit["lat"], hit["lon"]) < 250:
        return near
    raise ValueError(f"Nie znaleziono schronu „{name}”.")


_NEEDS_STEP_FREE = re.compile(r"wózek|wozek|wózk|wozk|wheelchair|niepełnospraw|niepelnospraw|kul|chodzik|"
                              r"nie chodzi|leżąc|lezac|nosze", re.I)
_NEEDS_SLOW = re.compile(r"senior|starsz|ranny|ranni|niewidom|kul|chodzik|ciąż|ciaz|dzieci|niemowl|"
                         r"wózek|wozek|wózk|wozk|nie chodzi|ledwo\s+chodz|ci[ęe][żz]ko\s+chodz|"
                         r"powol|operacj|biodr|kolan|astm|tlen|\b(?:6[5-9]|[7-9]\d)\s*lat", re.I)


# ── Narzędzia ─────────────────────────────────────────────────────────────
def set_threat(threat: str, power_outage: bool = False) -> dict:
    """Ogłasza alarm i rodzaj ataku na podstawie OFICJALNEGO ostrzeżenia (Alert RCB, RSO, służby).
    Wymaga zatwierdzenia operatora.

    Args:
        threat: rodzaj ataku: "ballistic" (rakieta balistyczna – bardzo mało czasu),
            "cruise" (rakieta manewrująca) albo "drone" (drony)
        power_outage: true, jeśli nie ma prądu (windy nie działają)
    """
    if threat not in THREATS:
        raise ValueError(f"Nieznany rodzaj ataku „{threat}”. Dozwolone: {', '.join(THREATS)}.")
    ensure_db()
    t = THREATS[threat]
    from core.runtime import request_approval
    preview = (f"OGŁOSZENIE ALARMU: {t['label']} (limit czasu dojścia: {t['time_budget_min']} min)"
               + ("\nBrak prądu (windy nie działają)." if power_outage else "")
               + "\nUruchomi syrenę, komunikat głosowy oraz wyznaczy instrukcje dla zarejestrowanych mieszkańców.")
    if not request_approval(f"Ogłosić alarm: {t['label']}", preview):
        with get_conn() as conn:
            cur_phase = _alert(conn)["phase"]
        return {"approved": False, "phase": cur_phase,
                "reason": "Operator nie zatwierdził ogłoszenia alarmu.", "source": ["operator"]}
    with get_conn() as conn:
        conn.execute("""UPDATE alert_state SET threat = ?, phase = 'alarm', power_outage = ?,
                        updated_at = datetime('now','localtime') WHERE id = 1""", (threat, int(power_outage)))
    from audio.tts import play_siren, speak
    play_siren("alarm")
    speak(f"Uwaga! Uwaga! Uwaga! Ogłaszam alarm. Zagrożenie: {t['label']}. Słuchaj komunikatów dla swojego sektora.", "pl")
    from tools.residents import plan_residents
    residents = plan_residents()
    return {"approved": True, "phase": "alarm", "threat": threat, "label": t["label"],
            "residents_auto_planned": {"count": residents["residents_planned"], "decisions": residents["decisions"],
                                       "complex_cases_for_ai": residents["complex_cases_for_ai"],
                                       "note": "Zarejestrowani mieszkańcy dostali standardowe instrukcje; "
                                               "przypadki z nietypowym opisem (complex_cases_for_ai) wymagają oceny AI."},
            "time_budget_min": t["time_budget_min"], "power_outage": power_outage,
            "note": "Limit czasu dojścia to parametr modelu (README).",
            "source": cite("psp_air", section="rozdz. 4") + cite("model")}


def add_hazard(type: str, location: str, radius_m: int = 0, description: str = "") -> dict:
    """Dodaje strefę zagrożenia na mapę i automatycznie przekierowuje grupy, których to dotyczy.
    Wymaga zatwierdzenia operatora.

    Args:
        type: "strike", "fire", "collapse", "uxo", "chemical", "flood" albo "radiation"
        location: nazwa miejsca w mianowniku, np. "Tamka", "Plac Trzech Krzyży"
        radius_m: promień strefy w metrach (0 = wartość domyślna dla typu)
        description: krótki opis ze zgłoszenia
    """
    if type not in HAZARDS:
        raise ValueError(f"Nieznany typ „{type}”. Dozwolone: {', '.join(HAZARDS)}.")
    ensure_db()
    place = geocode(location)
    radius = radius_m or HAZARDS[type]["default_radius_m"]
    from core.runtime import request_approval
    preview = (f"NOWA STREFA ZAGROŻENIA: {HAZARDS[type]['label']} – {place['matched']} (promień {radius} m)\n"
               + (f"Opis: {description}\n" if description else "")
               + "Zablokuje przejście przez strefę i przeliczy trasy zagrożonych grup.")
    if not request_approval(f"Dodać strefę: {HAZARDS[type]['label']} ({place['matched']})", preview):
        return {"approved": False, "summary": "Operator nie zatwierdził dodania strefy zagrożenia.",
                "source": ["operator"]}
    with get_conn() as conn:
        cur = conn.execute("""INSERT INTO hazards (type, location, lat, lon, radius_m, description)
                              VALUES (?, ?, ?, ?, ?, ?)""",
                           (type, place["matched"], place["lat"], place["lon"], radius, description))
        hid = cur.lastrowid
        _sync_router(conn)
        hazards = _hazards(conn)
        affected = []
        router = get_router()
        for g in conn.execute("SELECT * FROM groups WHERE status = 'assigned'").fetchall():
            g = dict(g)
            path = json.loads(g["route_nodes"] or "[]")
            hit = router.path_crosses(path, hazards) if path else None
            sh = conn.execute("SELECT * FROM shelters WHERE id = ?", (g["shelter_id"],)).fetchone()
            bad_shelter = bool(sh) and bool(shelter_problems(dict(sh), {"people": 0, "step_free": g["step_free"]},
                                                             _alert(conn)["threat"], hazards,
                                                             bool(_alert(conn)["power_outage"]),
                                                             check_capacity=False))
            near_chem = type == "chemical" and in_chemical_influence(g["lat"], g["lon"], hazards)
            # grupa stoi w nowej strefie zagrożenia – musi dostać nową instrukcję (wyjść ze strefy)
            inside_new = haversine_m(g["lat"], g["lon"], place["lat"], place["lon"]) <= radius
            if hit or bad_shelter or inside_new or (near_chem and g["decision"] != "stay_sealed"):
                affected.append(g["id"])
    changes = [_replan(gid) for gid in affected]
    with get_conn() as conn:
        inside = {r["id"] for r in conn.execute("SELECT id, lat, lon FROM groups WHERE status = 'assigned'")
                  if haversine_m(r["lat"], r["lon"], place["lat"], place["lon"]) <= radius}
    changes = [c for c in changes if c.get("changed") or c["group_id"] in inside]
    summary = f"Dodano strefę: {HAZARDS[type]['label']} – {place['matched']} (promień {radius} m)."
    sent = None
    if changes:
        from tools.broadcast import DECISION_PL, broadcast_groups
        sent = broadcast_groups([c["group_id"] for c in changes], reason=summary)
        people = sum(c.get("people", 0) for c in changes)
        kinds = sorted({DECISION_PL.get(c["decision"], c["decision"]) for c in changes})
        summary += (f" Zmieniono decyzję dla {len(changes)} grup ({people} os.): {'; '.join(kinds)}."
                    f" Nadano nowe komunikaty: {sent.get('sent', 0)}.")
    else:
        summary += " Żadna grupa nie wymagała zmiany trasy."
    return {"summary": summary, "hazard_id": hid, "type": type, "label": HAZARDS[type]["label"],
            "location": place["matched"], "radius_m": radius,
            "replanned_groups": [{"group_id": c["group_id"], "people": c.get("people"), "decision": c["decision"],
                                  "shelter": c.get("shelter")} for c in changes],
            "broadcasts": sent, "source": [DB_SOURCE]}


def report_shelter_status(shelter: str, status: str, note: str = "") -> dict:
    """Aktualizuje stan schronu ze zgłoszenia i przekierowuje grupy, które do niego idą.

    Args:
        shelter: nazwa schronu, np. "Politechnika"
        status: "open", "closed" (zamknięty / wejście zablokowane) albo "full" (pełny)
        note: krótki opis ze zgłoszenia
    """
    if status not in ("open", "closed", "full"):
        raise ValueError("status musi być: open, closed albo full")
    ensure_db()
    with get_conn() as conn:
        s = _find_shelter(conn, shelter)
        conn.execute("UPDATE shelters SET status = ?, note = ? WHERE id = ?", (status, note or None, s["id"]))
        waiting = [r["id"] for r in conn.execute(
            "SELECT id FROM groups WHERE shelter_id = ? AND status = 'assigned' ORDER BY id DESC", (s["id"],))]
    changes = []
    if status == "closed":
        changes = [c for c in (_replan(gid) for gid in waiting) if c.get("changed")]
    label = {"open": "otwarty", "closed": "zamknięty", "full": "pełny"}[status]
    summary = f"Schron „{s['name']}” oznaczony jako {label} – nie kierujemy tam nowych osób." if status != "open" \
        else f"Schron „{s['name']}” znowu przyjmuje ludzi."
    sent = None
    if changes:
        from tools.broadcast import broadcast_groups
        sent = broadcast_groups([c["group_id"] for c in changes], reason=summary)
        summary += f" Przekierowano {len(changes)} grup, nadano komunikaty: {sent.get('sent', 0)}."
    return {"summary": summary, "shelter": s["name"], "status": status,
            "replanned_groups": [{"group_id": c["group_id"], "decision": c["decision"], "shelter": c.get("shelter")}
                                 for c in changes],
            "broadcasts": sent, "source": [DB_SOURCE]}


def report_group(location: str, people: int, needs: str = "", unit: str = DEFAULT_UNIT) -> dict:
    """Rejestruje grupę ludzi, którą trzeba skierować do schronienia.

    Args:
        location: nazwa miejsca w mianowniku, np. "Plac Politechniki", "Tamka"
        people: liczba osób
        needs: szczególne potrzeby, np. "wózek", "seniorzy", "dzieci", "ranny" (puste, jeśli brak)
        unit: jednostka lokalna (domyślnie Kampus PW)
    """
    ensure_db()
    place = geocode(location)
    step_free = bool(_NEEDS_STEP_FREE.search(needs or ""))
    reduced = bool(_NEEDS_SLOW.search(needs or ""))
    with get_conn() as conn:
        cur = conn.execute("""INSERT INTO groups (location, sector, lat, lon, people, needs, step_free, reduced, unit)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (place["matched"], sector_of(place["lat"], place["lon"]), place["lat"], place["lon"],
                            int(people), needs or None, int(step_free), int(reduced), unit or DEFAULT_UNIT))
    return {"group_id": cur.lastrowid, "location": place["matched"], "matched_exactly": place["exact"],
            "sector": sector_of(place["lat"], place["lon"]), "people": int(people),
            "needs_step_free_route": step_free, "reduced_speed": reduced,
            "next": "Wywołaj assign_evacuation dla tej grupy.", "source": [DB_SOURCE]}


def _release(conn, g: dict) -> None:
    """Zwalnia miejsce w schronie i obciążenie trasy poprzedniego przydziału."""
    if g["shelter_id"] and g["status"] == "assigned":
        conn.execute("UPDATE shelters SET occupancy = MAX(0, occupancy - ?) WHERE id = ?",
                     (g["people"], g["shelter_id"]))
        path = json.loads(g["route_nodes"] or "[]")
        get_router().remove_load(path, g["people"])
        _save_load(conn, path, -g["people"])


def _assign(conn, g: dict) -> dict:
    alert = _alert(conn)
    _sync_router(conn)
    router = get_router()
    shelters = _shelters(conn)
    plan = plan_group(router, g, shelters, alert["threat"], _hazards(conn), bool(alert["power_outage"]))
    route, streets, split = [], [], None
    if plan.get("people") and plan["people"] < g["people"]:
        # podział grupy: ta część idzie do wybranego schronu, reszta jako nowa grupa
        rest = g["people"] - plan["people"]
        conn.execute("UPDATE groups SET people = ? WHERE id = ?", (plan["people"], g["id"]))
        cur = conn.execute("""INSERT INTO groups (location, sector, lat, lon, people, needs, step_free, reduced, unit)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (g["location"], g["sector"], g["lat"], g["lon"], rest, g["needs"],
                            g["step_free"], g["reduced"], g.get("unit") or DEFAULT_UNIT))
        split = {"group_id": cur.lastrowid, "people": rest}
        g = dict(g, people=plan["people"])
    if plan["decision"] == "shelter":
        s = plan["shelter"]
        conn.execute("UPDATE shelters SET occupancy = occupancy + ? WHERE id = ?", (g["people"], s["id"]))
        router.add_load(plan["path"], g["people"])
        _save_load(conn, plan["path"], g["people"])
        route = router.path_coords(plan["path"], step=1)
        streets = router.path_streets(plan["path"])
    conn.execute("""UPDATE groups SET decision = ?, shelter_id = ?, walk_min = ?, route = ?, route_nodes = ?,
                    streets = ?, reason = ?, status = 'assigned', synced = 1 WHERE id = ?""",
                 (plan["decision"], plan["shelter"]["id"] if plan["shelter"] else None, plan["walk_min"],
                  json.dumps(route), json.dumps(plan["path"]), json.dumps(streets, ensure_ascii=False),
                  plan["reason"], g["id"]))
    out = {"group_id": g["id"], "people": g["people"], "decision": plan["decision"], "reason": plan["reason"],
           "rejected": plan["rejected"]}
    if split:
        rest = dict(conn.execute("SELECT * FROM groups WHERE id = ?", (split["group_id"],)).fetchone())
        out["split_rest"] = _assign(conn, rest)
    if plan["decision"] == "shelter":
        s = plan["shelter"]
        out.update({"shelter": s["name"], "shelter_kind": s["kind"], "walk_min": plan["walk_min"],
                    "streets": streets, "occupancy_after": f"{s['occupancy'] + g['people']}/{s['capacity']}",
                    "source": [DB_SOURCE, "trasa: OpenStreetMap (graf offline)"] + cite("psp_air", section="rozdz. 3–4")})
    else:
        out.update({"steps": [st["text"] for st in plan["steps"]], "source": plan["sources"]})
    return out


def _replan(group_id: int) -> dict:
    with get_conn() as conn:
        g = conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        if not g:
            return {"group_id": group_id, "changed": False}
        g = dict(g)
        old = (g["decision"], g["shelter_id"])
        _release(conn, g)
        out = _assign(conn, g)
        new = conn.execute("SELECT decision, shelter_id FROM groups WHERE id = ?", (group_id,)).fetchone()
        out["changed"] = old != (new["decision"], new["shelter_id"])
        return out


def assign_evacuation(group_id: int) -> dict:
    """Wybiera dla grupy najbezpieczniejszy schron i trasę (otwarty, z miejscem, w zasięgu czasu,
    dostępny dla grupy, z dala od stref zagrożenia i infrastruktury krytycznej, z rozkładaniem tłoku).
    Jeśli żaden schron się nie nadaje – zaleca pozostanie w budynku.

    Args:
        group_id: numer grupy z report_group
    """
    ensure_db()
    with get_conn() as conn:
        g = conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        if not g:
            raise ValueError(f"Nie ma grupy nr {group_id}.")
        g = dict(g)
        if _alert(conn)["phase"] != "alarm":
            raise ValueError("Alarm nie jest ogłoszony – najpierw set_threat na podstawie oficjalnego ostrzeżenia.")
        _release(conn, g)
        return _assign(conn, g)


def evacuate_group(location: str, people: int, needs: str = "", language: str = "pl",
                   unit: str = DEFAULT_UNIT) -> dict:
    """Grupa ludzi w konkretnym miejscu: rejestruje grupę, wybiera schron i trasę (albo „zostań w budynku”)
    i nadaje komunikat dla tej grupy (z samokontrolą i zatwierdzeniem operatora). Używaj dla każdej grupy.

    Args:
        location: nazwa miejsca w mianowniku, np. "Plac Politechniki", "Tamka"
        people: liczba osób
        needs: szczególne potrzeby, np. "wózek", "seniorzy", "dzieci" (puste, jeśli brak)
        language: język komunikatu: "pl", "en" albo "uk"
        unit: jednostka lokalna (domyślnie Kampus PW)
    """
    from tools.broadcast import broadcast_alert
    g = report_group(location, people, needs, unit=unit)
    results, todo = [], [assign_evacuation(g["group_id"])]
    while todo:
        a = todo.pop()
        b = broadcast_alert(a["group_id"], language)
        results.append({"group_id": a["group_id"], "people": a["people"], "decision": a["decision"],
                        "shelter": a.get("shelter"), "walk_min": a.get("walk_min"), "reason": a["reason"],
                        "broadcast_sent": b.get("sent"), "steps": b.get("steps") or a.get("steps"),
                        "not_sent_because": None if b.get("sent") else (b.get("reason") or b.get("self_check"))})
        if "split_rest" in a:
            todo.append(a["split_rest"])
    kind_pl = {"metro": "stacja metra", "parking": "garaż podziemny", "schron": "schron", "ukrycie": "ukrycie",
               "mds": "miejsce doraźnego schronienia"}
    with get_conn() as conn:
        kinds = {r["name"]: r["kind"] for r in conn.execute("SELECT name, kind FROM shelters")}
    lines = []
    for r in results:
        if r["decision"] == "shelter":
            kind = kind_pl.get(kinds.get(r["shelter"]), "schron")
            what = r["shelter"] if r["shelter"].lower().startswith(kind.split()[0]) else f"{kind} {r['shelter']}"
            lines.append(f"{r['people']} os. → {what}, ok. {max(1, round(r['walk_min'] or 1))} min marszu.")
        elif r["decision"] == "stay_sealed":
            lines.append(f"{r['people']} os. → zostają w budynku i uszczelniają pomieszczenie (skażenie w pobliżu).")
        else:
            lines.append(f"{r['people']} os. → zostają w budynku (brak bezpiecznego schronu w zasięgu czasu).")
        if not r["broadcast_sent"]:
            lines[-1] += " Komunikat NIE został nadany."
    summary = f"{g['location']}: " + " ".join(lines)
    return {"summary": summary, "location": g["location"], "sector": g["sector"], "groups": results,
            "source": [DB_SOURCE, "trasa: OpenStreetMap (graf offline)"] + cite("psp_air", section="rozdz. 3–4")}


def find_shelters(location: str, limit: int = 5) -> dict:
    """Pokazuje schrony w pobliżu miejsca z oceną, czy nadają się przy obecnym zagrożeniu.

    Args:
        location: nazwa miejsca w mianowniku
        limit: ile schronów pokazać
    """
    ensure_db()
    place = geocode(location)
    with get_conn() as conn:
        alert, hazards = _alert(conn), _hazards(conn)
        rows = sorted((dict(r) for r in conn.execute("SELECT * FROM shelters")),
                      key=lambda s: haversine_m(place["lat"], place["lon"], s["lat"], s["lon"]))[:int(limit)]
    out = []
    for s in rows:
        problems = shelter_problems(s, {"people": 1}, alert["threat"], hazards, bool(alert["power_outage"]))
        out.append({"name": s["name"], "kind": s["kind"],
                    "distance_m": round(haversine_m(place["lat"], place["lon"], s["lat"], s["lon"])),
                    "free": s["capacity"] - s["occupancy"], "status": s["status"],
                    "step_free": bool(s["step_free"]), "near_critical": s["near_critical"],
                    "ok": not problems, "problems": problems})
    return {"location": place["matched"], "shelters": out, "source": [DB_SOURCE]}


def get_status() -> dict:
    """Podsumowanie sytuacji: rodzaj alarmu, zapełnienie schronów, strefy zagrożenia, grupy."""
    ensure_db()
    with get_conn() as conn:
        alert = _alert(conn)
        shelters = [dict(r) for r in conn.execute(
            "SELECT name, kind, occupancy, capacity, status FROM shelters "
            "WHERE type != 'open_space' ORDER BY 1.0 * occupancy / capacity DESC LIMIT 8")]
        hazards = [{"type": h["type"], "location": h["location"], "radius_m": h["radius_m"]}
                   for h in _hazards(conn)]
        groups = conn.execute("""SELECT decision, COUNT(*) n, SUM(people) p FROM groups
                                 WHERE status = 'assigned' GROUP BY decision""").fetchall()
        waiting = conn.execute("SELECT COUNT(*), COALESCE(SUM(people), 0) FROM groups "
                               "WHERE status = 'reported'").fetchone()
    return {"phase": alert["phase"], "threat": THREATS.get(alert["threat"] or "", {}).get("label"),
            "power_outage": bool(alert["power_outage"]),
            "busiest_shelters": [{"name": s["name"], "occupancy": f"{s['occupancy']}/{s['capacity']}",
                                  "status": s["status"]} for s in shelters],
            "hazards": hazards,
            "groups": {r["decision"]: {"groups": r["n"], "people": r["p"]} for r in groups},
            "unassigned_groups": {"groups": waiting[0], "people": waiting[1]},
            "source": [DB_SOURCE]}


def all_clear() -> dict:
    """Odwołanie alarmu: plan stopniowego wychodzenia ze schronów falami (żeby nie było tłoku
    przy wyjściach) i lista stref, których trzeba unikać. Wymaga zatwierdzenia operatora."""
    ensure_db()
    from core.runtime import request_approval
    with get_conn() as conn:
        shelters = [dict(r) for r in conn.execute(
            "SELECT * FROM shelters WHERE occupancy > 0 ORDER BY 1.0 * occupancy / capacity DESC, occupancy DESC")]
        hazards = [{"type": HAZARDS[h["type"]]["label"], "location": h["location"]} for h in _hazards(conn)]
    waves = [{"wave": i + 1, "start_min": i * RELEASE_WAVE_MIN, "shelter": s["name"], "people": s["occupancy"]}
             for i, s in enumerate(shelters)]
    avoid = ", ".join(f"{h['location']} ({h['type']})" for h in hazards) or "brak zgłoszonych"
    preview = ("ODWOŁANIE ALARMU – wychodzenie falami co "
               f"{RELEASE_WAVE_MIN} min:\n" + "\n".join(
                   f"  fala {w['wave']} (+{w['start_min']} min): {w['shelter']} – {w['people']} os." for w in waves)
               + f"\nUnikać: {avoid}")
    if not request_approval("Odwołanie alarmu i plan wychodzenia ze schronów", preview):
        return {"sent": False, "reason": "Operator nie zatwierdził odwołania alarmu.", "source": [DB_SOURCE]}
    with get_conn() as conn:
        conn.execute("UPDATE alert_state SET phase = 'all_clear', updated_at = datetime('now','localtime') WHERE id = 1")
        steps = ALL_CLEAR_STEPS["steps"] + [{"icon": "warning", "text": f"Unikaj: {avoid}."}]
        text = "Alarm odwołany. " + " ".join(st["text"] for st in steps)
        conn.execute("""INSERT INTO broadcasts (kind, sector, text, steps, sources, approved)
                        VALUES ('all_clear', 'wszystkie', ?, ?, ?, 1)""",
                     (text, json.dumps(steps, ensure_ascii=False), json.dumps(ALL_CLEAR_STEPS["sources"],
                                                                              ensure_ascii=False)))
        conn.execute("UPDATE groups SET status = 'released' WHERE status = 'assigned'")
        # ludzie wychodzą → schrony, kwoty i obciążenie ulic wracają do zera
        # (inaczej przy kolejnym alarmie tej samej nocy schrony wyglądałyby na pełne)
        conn.execute("UPDATE shelters SET occupancy = 0")
        conn.execute("DELETE FROM quotas")
        conn.execute("DELETE FROM edge_load")
    get_router().load.clear()
    from audio.tts import play_siren, speak
    play_siren("all_clear")
    speak(text, "pl")
    return {"sent": True, "phase": "all_clear", "waves": waves, "avoid": hazards,
            "steps": [st["text"] for st in steps], "source": ALL_CLEAR_STEPS["sources"]}


def what_to_take() -> dict:
    """Co zabrać ze sobą przy alarmie (z oficjalnych poradników)."""
    return {"what_to_take": WHAT_TO_TAKE["text"], "source": WHAT_TO_TAKE["sources"]}
