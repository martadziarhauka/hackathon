"""
Geografia offline: odległości, sektory i wyszukiwanie miejsc po nazwie (bez internetu).

Gazetteer (spis miejsc) budowany jest z:
  - data/landmarks.csv       – ważne miejsca dodane ręcznie (współrzędne przybliżone)
  - data/street_points.csv   – punkty wzdłuż nazwanych ulic z OSM (scripts/download_map.py)
  - tabeli shelters i critical_sites w bazie
"""
import csv
import difflib
import math
import re
import unicodedata
from functools import lru_cache

from core.config import DATA, SECTORS

EARTH_R = 6_371_000


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def sector_of(lat: float, lon: float) -> str:
    """Najbliższy sektor (po środku sektora)."""
    return min(SECTORS, key=lambda s: haversine_m(lat, lon, *SECTORS[s]))


# ── Normalizacja nazw ─────────────────────────────────────────────────────
_PREFIX = re.compile(r"^(ul\.?|ulica|al\.?|aleja|aleje|pl\.?|os\.?|róg|rog|przy|na|okolice|w|we)\s+", re.I)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("Ł", "L"))
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def normalize(name: str, split_conj: bool = False) -> str:
    name = name.strip().strip(".,;:!?\"'„”")
    if split_conj or re.match(r"^(r[oó]g|skrzy[żz]owanie)\s+", name, re.I):
        name = re.split(r"\s+(i|oraz|przy|koło|kolo|/)\s+", name, flags=re.I)[0]
    else:
        name = re.split(r"\s*(/|oraz)\s*", name, flags=re.I)[0]
    for _ in range(3):
        name = _PREFIX.sub("", name)
    name = re.sub(r"\s+\d+[a-zA-Z]?(/\d+)?\b.*$", "", name)  # numery domów
    return _fold(re.sub(r"\s+", " ", name)).strip()


# ── Spis miejsc ───────────────────────────────────────────────────────────
@lru_cache(maxsize=1)
def _static_places() -> list[dict]:
    places = []
    path = DATA / "landmarks.csv"
    if path.exists():
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                places.append({"name": r["name"], "lat": float(r["lat"]), "lon": float(r["lon"]),
                               "kind": r.get("kind", "landmark"), "source": r.get("source", "landmarks.csv")})
    path = DATA / "street_points.csv"
    if path.exists():
        streets: dict[str, list] = {}
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                streets.setdefault(r["name"], []).append((float(r["lat"]), float(r["lon"])))
        for name, pts in streets.items():
            pts.sort()
            mid = pts[len(pts) // 2]                       # punkt „środkowy” ulicy
            places.append({"name": name, "lat": mid[0], "lon": mid[1],
                           "kind": "street", "source": "OpenStreetMap"})
    return places


def _db_places() -> list[dict]:
    from core.db import get_conn
    places = []
    try:
        with get_conn() as conn:
            for r in conn.execute("SELECT name, lat, lon, kind FROM shelters"):
                places.append({"name": r["name"], "lat": r["lat"], "lon": r["lon"],
                               "kind": f"shelter:{r['kind']}", "source": "baza schronów"})
            for r in conn.execute("SELECT name, lat, lon, kind FROM critical_sites"):
                places.append({"name": r["name"], "lat": r["lat"], "lon": r["lon"],
                               "kind": f"critical:{r['kind']}", "source": "infrastruktura krytyczna"})
    except Exception:
        pass
    return places


def all_places() -> list[dict]:
    return _static_places() + _db_places()


def geocode(text: str) -> dict:
    """Zamienia nazwę miejsca na współrzędne. Zwraca też, do czego dopasowano nazwę.

    Raises ValueError z podpowiedziami, jeśli nic nie pasuje.
    """
    # współrzędne podane wprost: „52.23, 21.01”
    m = re.match(r"^\s*(5\d\.\d+)\s*[,; ]\s*(2\d\.\d+)\s*$", text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        return {"query": text, "matched": f"{lat:.5f}, {lon:.5f}", "lat": lat, "lon": lon,
                "kind": "coords", "exact": True}

    q = normalize(text)
    places = all_places()
    by_norm: dict[str, dict] = {}
    for p in places:
        by_norm.setdefault(normalize(p["name"]), p)

    def result(p, exact):
        return {"query": text, "matched": p["name"], "lat": p["lat"], "lon": p["lon"],
                "kind": p["kind"], "exact": exact}

    def _lookup(q: str) -> dict | None:
        if not q:
            return None
        if q in by_norm:
            return result(by_norm[q], True)
        # całe słowo zawarte w nazwie („Politechniki” → „Plac Politechniki”)
        contains = [n for n in by_norm if q in n.split() or n.endswith(" " + q) or n.startswith(q + " ")]
        if contains:
            return result(by_norm[min(contains, key=len)], False)
        close = difflib.get_close_matches(q, list(by_norm), n=1, cutoff=0.85)
        if close:
            return result(by_norm[close[0]], False)
        # odmiana przez przypadki: „Tamce” ~ „Tamka”, „Solca” ~ „Solec”, „Nowym Świecie” ~ „Nowy Świat”
        def word_ok(qw: str, cw: str) -> bool:
            if qw == cw:
                return True
            if len(qw) < 4 or len(cw) < 4:
                return False
            stem = qw[:max(3, len(qw) - 2)]
            max_diff = 1 if len(stem) == 3 else 2
            return cw.startswith(stem) and abs(len(cw) - len(qw)) <= max_diff

        q_words = q.split()
        stems = [n for n in by_norm
                 if len(n.split()) >= len(q_words)
                 and all(any(word_ok(qw, cw) for cw in n.split()) for qw in q_words)]
        if stems:
            return result(by_norm[min(stems, key=len)], False)
        if len(q_words) > 1:
            same_len = [n for n in by_norm if len(n.split()) == len(q_words)]
            close = difflib.get_close_matches(q, same_len, n=1, cutoff=0.68)
            if close and all(any(cw[:3] == qw[:3] for cw in close[0].split()) for qw in q_words if len(qw) >= 3):
                return result(by_norm[close[0]], False)
        return None

    hit = _lookup(q)
    if hit:
        return hit
    q_split = normalize(text, split_conj=True)
    if q_split != q:
        hit = _lookup(q_split)
        if hit:
            return hit
    hints = difflib.get_close_matches(q, list(by_norm), n=5, cutoff=0.4)
    raise ValueError(f"Nie znaleziono miejsca „{text}”. Podobne: "
                     + ", ".join(by_norm[h]["name"] for h in hints) if hints else
                     f"Nie znaleziono miejsca „{text}” w lokalnym spisie miejsc.")


# ── Nazwy ulic wzdłuż trasy ───────────────────────────────────────────────
@lru_cache(maxsize=1)
def _street_index():
    path = DATA / "street_points.csv"
    pts = []
    if path.exists():
        with open(path, encoding="utf-8") as f:
            pts = [(float(r["lat"]), float(r["lon"]), r["name"]) for r in csv.DictReader(f)]
    if pts:
        return pts, 40          # dokładne punkty ulic z OSM
    landmarks = [(p["lat"], p["lon"], p["name"]) for p in _static_places() if p["kind"] == "street"]
    return landmarks, 150       # tylko przybliżone środki ulic – większy promień


def nearest_street(lat: float, lon: float, max_m: float | None = None) -> str | None:
    index, default_m = _street_index()
    best, best_d = None, max_m or default_m
    box = max(0.002, best_d / 111_000)
    for plat, plon, name in index:
        if abs(plat - lat) > box or abs(plon - lon) > box * 1.6:
            continue
        d = haversine_m(lat, lon, plat, plon)
        if d < best_d:
            best, best_d = name, d
    return best


def streets_along(coords: list[tuple[float, float]], every_m: float = 60) -> list[str]:
    """Kolejne nazwy ulic wzdłuż trasy (bez powtórzeń)."""
    names, walked, last = [], every_m, None
    for lat, lon in coords:
        if last is not None:
            walked += haversine_m(last[0], last[1], lat, lon)
        last = (lat, lon)
        if walked < every_m:
            continue
        walked = 0
        n = nearest_street(lat, lon)
        if n and (not names or names[-1] != n):
            names.append(n)
    return names
