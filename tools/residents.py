"""
Mieszkańcy zarejestrowani PRZED kryzysem (miejsce, liczba osób, potrzeby).
Gdy zostanie ogłoszony alarm, agent sam liczy każdemu osobistą instrukcję:
dokąd iść albo czy zostać w budynku. Mieszkaniec widzi ją w telefonie („Moja instrukcja”)
przez lokalną sieć Wi-Fi – bez internetu. Gdy sytuacja się zmienia (pożar, zamknięty schron),
instrukcja aktualizuje się sama.
"""
import json
import random
import re
import string

from audio.templates import build_message
from core.db import ensure_db, get_conn
from core.geo import geocode, sector_of
from core.scenarios import ALL_CLEAR_STEPS, THREATS
from tools.evacuation import _NEEDS_SLOW, _NEEDS_STEP_FREE, _alert, _assign, _hazards, _release

SOURCE = ["lokalna baza (data/koordynator.db) – dane mieszkańców tylko lokalnie"]
_CODE_CHARS = "".join(c for c in string.ascii_uppercase + string.digits if c not in "O0I1L")


def _new_code(conn) -> str:
    while True:
        code = "".join(random.choice(_CODE_CHARS) for _ in range(4))
        if not conn.execute("SELECT 1 FROM residents WHERE code = ?", (code,)).fetchone():
            return code


def register_resident(name: str, location: str, needs: str = "", people: int = 1, code: str = "") -> dict:
    """Rejestruje mieszkańca przed kryzysem. Zwraca kod do „Mojej instrukcji”."""
    ensure_db()
    place = geocode(location)
    with get_conn() as conn:
        code = (code or _new_code(conn)).upper()
        from core.db import nearest_router
        cur = conn.execute("""INSERT INTO residents (code, name, location, lat, lon, people, needs, router_id)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                           (code, name.strip(), place["matched"], place["lat"], place["lon"],
                            max(1, int(people)), needs or None, nearest_router(conn, place["lat"], place["lon"])))
        rid = cur.lastrowid
        alarm = _alert(conn)["phase"] == "alarm"
    if alarm:                                  # alarm już trwa → od razu instrukcja
        plan_residents(only_id=rid)
    from core.backup import backup
    backup("register_resident")
    return {"resident_id": rid, "code": code, "location": place["matched"], "source": SOURCE}


def plan_residents(only_id: int | None = None) -> dict:
    """Po ogłoszeniu alarmu: osobista decyzja dla każdego zarejestrowanego mieszkańca."""
    ensure_db()
    summary: dict[str, int] = {}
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
                """INSERT INTO groups (location, sector, lat, lon, people, needs, step_free, reduced, router_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (r["location"], sector_of(r["lat"], r["lon"]), r["lat"], r["lon"], r["people"], needs,
                 int(bool(_NEEDS_STEP_FREE.search(needs))), int(bool(_NEEDS_SLOW.search(needs))),
                 r["router_id"]))
            g = dict(conn.execute("SELECT * FROM groups WHERE id = ?", (cur.lastrowid,)).fetchone())
            out = _assign(conn, g)
            conn.execute("UPDATE residents SET group_id = ? WHERE id = ?", (g["id"], r["id"]))
            summary[out["decision"]] = summary.get(out["decision"], 0) + 1
    return {"residents_planned": len(rows), "decisions": summary, "source": SOURCE}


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
        base = {"found": True, "name": r["name"], "location": r["location"], "people": r["people"],
                "router": dict(rt) if rt else None,
                "needs": r["needs"], "phase": alert["phase"], "updated": alert["updated_at"],
                "threat": THREATS.get(alert["threat"] or "", {}).get("label")}
        if alert["phase"] == "none" or not r["group_id"]:
            return {**base, "kind": "none"}
        if alert["phase"] == "all_clear":
            return {**base, "kind": "all_clear", "header": "Alarm odwołany",
                    "steps": ALL_CLEAR_STEPS["steps"], "sources": ALL_CLEAR_STEPS["sources"],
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
