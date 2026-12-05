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


DECISION_PL = {"shelter": "idą do schronu", "stay_in_place": "zostają w budynku",
               "stay_sealed": "zostają w budynku i uszczelniają pomieszczenie (skażenie)"}


def broadcast_groups(group_ids: list[int], reason: str, language: str = "pl") -> dict:
    """Nowe komunikaty dla wielu grup naraz (po zmianie sytuacji) – JEDNO zatwierdzenie operatora."""
    if not group_ids:
        return {"sent": 0}
    ensure_db()
    items, failed = [], []
    with get_conn() as conn:
        hazards = _hazards(conn)
        for gid in group_ids:
            g = conn.execute("SELECT * FROM groups WHERE id = ?", (gid,)).fetchone()
            if not g:
                continue
            g = dict(g)
            verdict = self_check(conn, g)
            if not verdict["ok"]:
                failed.append({"group_id": gid, "errors": verdict["errors"]})
                continue
            sh = conn.execute("SELECT * FROM shelters WHERE id = ?", (g["shelter_id"],)).fetchone() \
                if g["shelter_id"] else None
            items.append((g, build_message(g, dict(sh) if sh else None, hazards, language)))
    if not items:
        return {"sent": 0, "failed_self_check": failed}
    preview = f"Powód: {reason}\n\n" + "\n\n".join(
        f"{m['header']}\n" + "\n".join(f"  {i + 1}. {st['text']}" for i, st in enumerate(m["steps"][:4]))
        for _, m in items)
    if not request_approval(f"Nowe komunikaty dla {len(items)} grup ({sum(g['people'] for g, _ in items)} os.)",
                            preview):
        return {"sent": 0, "reason": "Operator nie zatwierdził komunikatów."}
    with get_conn() as conn:
        for g, m in items:
            src = (CHEMICAL_SEALED if g["decision"] == "stay_sealed" else STAY_IN_PLACE)["sources"] \
                if g["decision"] != "shelter" else cite("psp_air", section="rozdz. 3–4")
            cur = conn.execute("""INSERT INTO broadcasts (kind, group_id, sector, language, text, steps, sources, approved)
                                  VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
                               (m["kind"], g["id"], g["sector"], language, m["text"],
                                json.dumps(m["steps"], ensure_ascii=False), json.dumps(src, ensure_ascii=False)))
            write_visual(cur.lastrowid, m, src)
            speak(m["text"], language, repeat=SPEAK_REPEAT)
    return {"sent": len(items), "failed_self_check": failed}
