"""
Narzędzie agenta: samokontrola planu i nadanie komunikatu (syrena + głos + piktogramy).
Komunikat jest nadawany dopiero po pozytywnej samokontroli i zatwierdzeniu przez operatora.
"""
import json

from audio.templates import build_message, write_visual
from audio.tts import engine, speak
from core.config import SPEAK_REPEAT
from core.db import ensure_db, get_conn
from core.runtime import request_approval
from core.scenarios import CHEMICAL_SEALED, STAY_IN_PLACE, WHAT_TO_TAKE, cite
from tools.evacuation import _alert, _hazards, _sync_router
from tools.planner import shelter_problems
from tools.routing import get_router


def self_check(conn, group: dict) -> dict:
    """Sprawdza plan grupy przed nadaniem komunikatu. Zwraca listę sprawdzeń i błędów."""
    checks, errors = [], []
    alert, hazards = _alert(conn), _hazards(conn)
    _sync_router(conn)
    router = get_router()

    def check(ok: bool, name: str, detail: str = ""):
        checks.append({"check": name, "ok": ok})
        if not ok:
            errors.append(f"{name}: {detail}" if detail else name)

    check(alert["phase"] == "alarm", "alarm ogłoszony", "brak aktywnego alarmu")
    check(group["decision"] in ("shelter", "stay_in_place", "stay_sealed"), "decyzja istnieje",
          "grupa nie ma przydziału – najpierw assign_evacuation")
    if group["decision"] == "shelter":
        s = conn.execute("SELECT * FROM shelters WHERE id = ?", (group["shelter_id"],)).fetchone()
        check(s is not None, "schron istnieje")
        if s:
            s = dict(s)
            check(s["status"] != "closed", "schron otwarty", f"{s['name']} zamknięty")
            check(s["occupancy"] <= s["capacity"], "schron nieprzepełniony",
                  f"{s['occupancy']}/{s['capacity']}")
            problems = shelter_problems(s, {"people": 0, "step_free": group["step_free"]}, alert["threat"],
                                        hazards, bool(alert["power_outage"]), check_capacity=False)
            check(not problems, "schron właściwy dla zagrożenia i grupy", "; ".join(problems))
        path = json.loads(group["route_nodes"] or "[]")
        crossed = router.path_crosses(path, hazards)
        check(crossed is None, "trasa omija strefy zagrożenia",
              f"przechodzi przez: {crossed['location'] if crossed else ''}")
        if group["step_free"]:
            check(not router.path_has_steps(path), "trasa bez schodów", "na trasie są schody")
    return {"ok": not errors, "checks": checks, "errors": errors}


def broadcast_alert(group_id: int, language: str = "pl") -> dict:
    """Nadaje komunikat dla grupy/sektora: syrena + instrukcje głosowe krok po kroku + piktogramy
    dla osób niesłyszących. Najpierw samokontrola planu, potem zatwierdzenie przez operatora.

    Args:
        group_id: numer grupy (po assign_evacuation)
        language: "pl", "en" albo "uk"
    """
    ensure_db()
    if language not in ("pl", "en", "uk"):
        language = "pl"
    with get_conn() as conn:
        g = conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        if not g:
            raise ValueError(f"Nie ma grupy nr {group_id}.")
        g = dict(g)
        verdict = self_check(conn, g)
        if not verdict["ok"]:
            return {"sent": False, "self_check": verdict,
                    "next": "Popraw plan (np. assign_evacuation ponownie) – komunikat NIE został nadany.",
                    "source": ["samokontrola agenta"]}
        shelter = conn.execute("SELECT * FROM shelters WHERE id = ?", (g["shelter_id"],)).fetchone() \
            if g["shelter_id"] else None
        hazards = _hazards(conn)
    msg = build_message(g, dict(shelter) if shelter else None, hazards, language)
    if g["decision"] == "shelter":
        sources = cite("psp_air", section="rozdz. 3–4") + WHAT_TO_TAKE["sources"][-1:] + \
            ["trasa: OpenStreetMap (graf offline), schron: lokalna baza"]
    else:
        sources = (CHEMICAL_SEALED if g["decision"] == "stay_sealed" else STAY_IN_PLACE)["sources"]

    preview = "\n".join(f"  {i + 1}. {s['text']}" for i, s in enumerate(msg["steps"]))
    if not request_approval(f"Nadać komunikat – {msg['header']} (grupa {group_id}, {g['people']} os.)",
                            f"{msg['header']}\n{preview}\n\nSamokontrola: OK ({len(verdict['checks'])} sprawdzeń)"):
        return {"sent": False, "reason": "Operator nie zatwierdził komunikatu.", "source": ["operator"]}

    with get_conn() as conn:
        cur = conn.execute("""INSERT INTO broadcasts (kind, group_id, sector, language, text, steps, sources, approved)
                              VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
                           (msg["kind"], group_id, g["sector"], language, msg["text"],
                            json.dumps(msg["steps"], ensure_ascii=False), json.dumps(sources, ensure_ascii=False)))
        bid = cur.lastrowid
    visual = write_visual(bid, msg, sources)
    speak(msg["text"], language, repeat=SPEAK_REPEAT)   # syrena gra raz – przy ogłoszeniu alarmu
    return {"sent": True, "broadcast_id": bid, "header": msg["header"],
            "steps": [s["text"] for s in msg["steps"]], "self_check": "OK",
            "visual_screen": visual, "voice": engine(), "source": sources}
