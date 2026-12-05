"""
Narzędzia agenta: rejestracja osób w schronach i łączenie rodzin.
Dane osobowe przechowywane są wyłącznie lokalnie i widoczne tylko dla operatora.
"""
import difflib

from core.db import ensure_db, get_conn
from core.geo import normalize
from tools.evacuation import _find_shelter

SOURCE = ["lokalna baza (data/koordynator.db) – dane osobowe tylko lokalnie"]
ADULT_AGE = 18


def _person_rows(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT p.*, s.name AS shelter FROM people p LEFT JOIN shelters s ON s.id = p.shelter_id""")]


def _match(conn, name: str, n: int = 3) -> list[dict]:
    """Wyszukiwanie odporne na literówki i brak polskich znaków."""
    rows = _person_rows(conn)
    q = normalize(name)
    scored = []
    for r in rows:
        cand = normalize(r["name"])
        ratio = difflib.SequenceMatcher(None, q, cand).ratio()
        # „Kowalski” pasuje do „Kuba Kowalski” – porównujemy też pojedyncze słowa
        words = max((difflib.SequenceMatcher(None, q, w).ratio() for w in cand.split()), default=0)
        scored.append((max(ratio, words * 0.9), r))
    scored.sort(key=lambda x: -x[0])
    return [dict(r, score=round(s, 2)) for s, r in scored[:n] if s >= 0.6]


def _one(conn, name: str) -> dict:
    hits = _match(conn, name)
    if not hits:
        raise ValueError(f"Nie znaleziono osoby „{name}”.")
    if len(hits) > 1 and hits[0]["score"] - hits[1]["score"] < 0.05:
        raise ValueError(f"Niejednoznaczne: {', '.join(h['name'] for h in hits)}. Podaj pełne imię i nazwisko.")
    return hits[0]


def register_person(name: str, age: int, shelter: str, condition: str = "") -> dict:
    """Rejestruje osobę, która dotarła do schronu.

    Args:
        name: imię i nazwisko
        age: wiek w latach
        shelter: nazwa schronu
        condition: stan, np. "bez obrażeń", "lekko ranny"
    """
    ensure_db()
    with get_conn() as conn:
        s = _find_shelter(conn, shelter)
        cur = conn.execute("INSERT INTO people (name, age, shelter_id, condition) VALUES (?, ?, ?, ?)",
                           (name.strip(), int(age), s["id"], condition or None))
    return {"person_id": cur.lastrowid, "name": name.strip(), "shelter": s["name"], "source": SOURCE}


def link_family(person_a: str, person_b: str, relation: str) -> dict:
    """Zapisuje powiązanie rodzinne między dwiema zarejestrowanymi osobami.

    Args:
        person_a: imię i nazwisko pierwszej osoby
        person_b: imię i nazwisko drugiej osoby
        relation: kim jest person_a dla person_b, np. "matka", "ojciec", "babcia"
    """
    ensure_db()
    with get_conn() as conn:
        a, b = _one(conn, person_a), _one(conn, person_b)
        conn.execute("INSERT INTO family_links (person_a, person_b, relation) VALUES (?, ?, ?)",
                     (a["id"], b["id"], relation))
    return {"linked": f"{a['name']} – {relation} – {b['name']}", "source": SOURCE}


def find_person(name: str) -> dict:
    """Szuka osoby po imieniu i nazwisku (toleruje literówki). Mówi, w którym jest schronie i w jakim stanie.

    Args:
        name: imię i nazwisko (może być z błędami)
    """
    ensure_db()
    with get_conn() as conn:
        hits = _match(conn, name)
    if not hits:
        return {"found": False, "message": f"Brak osoby „{name}” w rejestrach schronów.", "source": SOURCE}
    return {"found": True,
            "matches": [{"name": h["name"], "age": h["age"], "shelter": h["shelter"],
                         "condition": h["condition"], "registered_at": h["registered_at"],
                         "match": h["score"]} for h in hits],
            "source": SOURCE}


def check_family(name: str) -> dict:
    """Sprawdza, gdzie są i w jakim stanie wszyscy członkowie rodziny danej osoby.

    Args:
        name: imię i nazwisko osoby
    """
    ensure_db()
    with get_conn() as conn:
        p = _one(conn, name)
        links = conn.execute("""SELECT person_a, person_b, relation FROM family_links
                                WHERE person_a = ? OR person_b = ?""", (p["id"], p["id"])).fetchall()
        people = {r["id"]: r for r in _person_rows(conn)}
    family = []
    for l in links:
        other = l["person_b"] if l["person_a"] == p["id"] else l["person_a"]
        o = people[other]
        rel = l["relation"] if l["person_a"] == other else f"{l['relation']} → {o['name']}"
        family.append({"name": o["name"], "relation": rel, "age": o["age"], "shelter": o["shelter"],
                       "condition": o["condition"],
                       "same_shelter": o["shelter_id"] == p["shelter_id"]})
    return {"person": p["name"], "shelter": p["shelter"], "condition": p["condition"],
            "family": family, "all_registered": bool(family), "source": SOURCE}


def unaccompanied_minors() -> dict:
    """Lista dzieci, które są w schronie bez żadnego dorosłego członka rodziny (priorytet)."""
    ensure_db()
    with get_conn() as conn:
        people = _person_rows(conn)
        links = conn.execute("SELECT person_a, person_b FROM family_links").fetchall()
    by_id = {p["id"]: p for p in people}
    out = []
    for child in (p for p in people if p["age"] is not None and p["age"] < ADULT_AGE):
        relatives = [by_id[l["person_b"] if l["person_a"] == child["id"] else l["person_a"]]
                     for l in links if child["id"] in (l["person_a"], l["person_b"])]
        adults_here = [r for r in relatives if (r["age"] or 0) >= ADULT_AGE and r["shelter_id"] == child["shelter_id"]]
        if not adults_here:
            elsewhere = [f"{r['name']} ({r['shelter']})" for r in relatives if (r["age"] or 0) >= ADULT_AGE]
            out.append({"name": child["name"], "age": child["age"], "shelter": child["shelter"],
                        "adult_relatives_elsewhere": elsewhere})
    return {"unaccompanied_minors": out, "count": len(out), "source": SOURCE}
