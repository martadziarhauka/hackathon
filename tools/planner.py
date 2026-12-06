"""
Algorytm wyboru schronu dla grupy – czysta logika (bez bazy), używana przez narzędzia
agenta i przez symulację „przed i po”.
"""
from core.config import (CHEMICAL_UNDERGROUND_BAN_FACTOR, CRITICAL_PENALTY_MIN,
                         REDUCED_SPEED_MPS, WALK_SPEED_MPS)
from core.geo import haversine_m
from core.scenarios import (CHEMICAL_SEALED, STAY_IN_PLACE, THREATS, allowed_types,
                            time_budget_min)


def chemical_zones(hazards: list[dict]) -> list[dict]:
    return [h for h in hazards if h["type"] == "chemical"]


def in_chemical_influence(lat, lon, hazards) -> dict | None:
    """Czy punkt leży w strefie wpływu skażenia (gdzie zakazujemy podziemi)."""
    for h in chemical_zones(hazards):
        if haversine_m(lat, lon, h["lat"], h["lon"]) <= h["radius_m"] * CHEMICAL_UNDERGROUND_BAN_FACTOR:
            return h
    return None


def _free_places(s: dict) -> int:
    """Wolne miejsca dostępne dla bieżącego routera (uwzględniając kwoty) lub ogółem."""
    return s["available"] if "available" in s else s["capacity"] - s["occupancy"]


def shelter_problems(s: dict, group: dict, threat: str | None, hazards: list[dict],
                     power_outage: bool, check_capacity: bool = True) -> list[str]:
    """Powody, dla których schron NIE nadaje się dla tej grupy (pusta lista = OK)."""
    problems = []
    if s["status"] == "closed":
        problems.append("schron zamknięty")
    if s["type"] not in allowed_types(threat):
        problems.append(f"typ „{s['type']}” nie chroni przed atakiem z powietrza")
    if s["type"] == "underground":
        chem = in_chemical_influence(s["lat"], s["lon"], hazards)
        if chem:
            problems.append(f"podziemie w strefie skażenia chemicznego ({chem.get('location') or 'zgłoszone'})")
    for h in hazards:
        # schron w strefie zagrożenia albo tuż przy niej (bufor 100 m – dym, gruz, kolejne uderzenia)
        if h["type"] != "chemical" and haversine_m(s["lat"], s["lon"], h["lat"], h["lon"]) <= h["radius_m"] + 100:
            problems.append(f"przy strefie zagrożenia: {h.get('location') or h['type']}")
    if check_capacity:
        free = _free_places(s)
        if s["status"] == "full" or free < group["people"]:
            problems.append(f"brak miejsca (wolne: {max(free, 0)})")
    if group.get("step_free"):
        if not s["step_free"] and not (s["needs_power"] and not power_outage):
            problems.append("niedostępny bez schodów" + (" (brak prądu – windy nie działają)"
                                                         if s["needs_power"] else ""))
    return problems


def plan_group(router, group: dict, shelters: list[dict], threat: str | None,
               hazards: list[dict], power_outage: bool, strategy: str = "agent") -> dict:
    """Wybiera schron i trasę dla grupy.

    strategy="agent"   – uwzględnia miejsce, tłok, dostępność, infrastrukturę krytyczną
    strategy="nearest" – jak zwykła mapa: najbliższy otwarty schron właściwego typu
    """
    lat, lon = group["lat"], group["lon"]

    # 1. Skażenie chemiczne lub radiacja w pobliżu → zostań w budynku, uszczelnij
    chem = in_chemical_influence(lat, lon, hazards) if strategy == "agent" else None
    if chem:
        return {"decision": "stay_sealed", "shelter": None, "path": [], "walk_min": 0,
                "reason": f"Grupa w strefie wpływu skażenia chemicznego ({chem.get('location') or 'zgłoszone'}) – "
                          "zostań w budynku i uszczelnij pomieszczenie; podziemia zakazane.",
                "steps": CHEMICAL_SEALED["steps"], "sources": CHEMICAL_SEALED["sources"], "rejected": []}
    if strategy == "agent":
        rad = next((h for h in hazards if h["type"] == "radiation"
                    and haversine_m(lat, lon, h["lat"], h["lon"]) <= h["radius_m"]), None)
        if rad:
            return {"decision": "stay_sealed", "shelter": None, "path": [], "walk_min": 0,
                    "reason": f"Grupa w strefie zagrożenia radiacyjnego ({rad.get('location') or 'zgłoszone'}) – "
                              "zostań w budynku i uszczelnij okna oraz wentylację.",
                    "steps": CHEMICAL_SEALED["steps"], "sources": CHEMICAL_SEALED["sources"], "rejected": []}

    budget_s = time_budget_min(threat) * 60
    speed = REDUCED_SPEED_MPS if group.get("reduced") else WALK_SPEED_MPS
    step_free = bool(group.get("step_free")) and strategy == "agent"
    src = router.nearest_node(lat, lon)
    exit_from = router.hazards_at(lat, lon, hazards)
    if strategy == "nearest":
        saved_load, router.load = router.load, {}
    try:
        cost, paths = router.reachable(src, speed, step_free, budget_s * (3 if strategy == "agent" else 1),
                                       exit_from=exit_from)
    finally:
        if strategy == "nearest":
            router.load = saved_load

    candidates, rejected, partial = [], [], []
    for s in shelters:
        node = s["node"]
        if strategy == "agent":
            problems = shelter_problems(s, group, threat, hazards, power_outage)
        else:
            problems = shelter_problems(s, group, threat, [], power_outage, check_capacity=False)
            problems = [p for p in problems if not p.startswith("niedostępny")]
        if node not in paths:
            if not problems:
                problems = ["poza zasięgiem lub trasa zablokowana"]
            rejected.append((haversine_m(lat, lon, s["lat"], s["lon"]), s, problems))
            continue
        path = paths[node]
        walk_s = router.path_length_m(path) / speed
        if walk_s > budget_s:
            problems = problems + [f"za daleko: {walk_s / 60:.1f} min (limit {budget_s / 60:.0f} min)"]
        if problems:
            free = _free_places(s)
            only_capacity = all(p.startswith("brak miejsca") for p in problems)
            if strategy == "agent" and only_capacity and s["status"] != "full" and free >= 20:
                partial.append((cost[node] / 60, walk_s, s, path, free))
            rejected.append((haversine_m(lat, lon, s["lat"], s["lon"]), s, problems))
            continue
        if strategy == "agent":
            occ_after = (s["occupancy"] + group["people"]) / s["capacity"]
            score = cost[node] / 60 + 6 * occ_after ** 2 + (CRITICAL_PENALTY_MIN if s["near_critical"] else 0)
        else:
            score = walk_s
        candidates.append((score, walk_s, s, path))

    rejected = [r for r in rejected if r[1]["type"] in allowed_types(threat)]   # bez parków itp.
    rejected.sort(key=lambda r: r[0])
    rejected_info = [{"shelter": s["name"], "why": "; ".join(p)} for _, s, p in rejected[:3]]

    if not candidates and partial:
        # nikt nie zmieści całej grupy → część grupy idzie tu, reszta dostanie osobny przydział
        partial.sort(key=lambda c: c[0])
        _, walk_s, best, path, free = partial[0]
        return {"decision": "shelter", "shelter": best, "path": path, "walk_min": round(walk_s / 60, 1),
                "people": free,
                "reason": f"Żaden schron w zasięgu nie zmieści całej grupy – {free} os. do „{best['name']}” "
                          f"({walk_s / 60:.1f} min), reszta grupy dostanie osobny przydział.",
                "steps": None, "sources": None, "rejected": rejected_info}

    if not candidates:
        return {"decision": "stay_in_place", "shelter": None, "path": [], "walk_min": 0,
                "reason": f"Brak odpowiedniego schronu osiągalnego w {budget_s / 60:.0f} min "
                          f"({THREATS.get(threat or '', {}).get('label', 'zagrożenie')}) – "
                          "bezpieczniej zostać w budynku.",
                "steps": STAY_IN_PLACE["steps"], "sources": STAY_IN_PLACE["sources"],
                "rejected": rejected_info}

    candidates.sort(key=lambda c: c[0])
    score, walk_s, best, path = candidates[0]
    reason = [f"Wybrano „{best['name']}”: {walk_s / 60:.1f} min marszu, "
              f"zapełnienie po przyjęciu {100 * (best['occupancy'] + group['people']) / best['capacity']:.0f}%."]
    nearest_ok = min(candidates, key=lambda c: c[1])
    if strategy == "agent" and nearest_ok[2]["id"] != best["id"]:
        why = []
        n = nearest_ok[2]
        if n["near_critical"]:
            why.append(f"blisko infrastruktury krytycznej ({n['near_critical']})")
        occ = (n["occupancy"] + group["people"]) / n["capacity"]
        if occ > 0.7:
            why.append(f"byłby zapełniony w {100 * occ:.0f}%")
        if not why:
            why.append("trasa bardziej zatłoczona")
        reason.append(f"Bliższy „{n['name']}” pominięty: {', '.join(why)}.")
    if rejected_info:
        reason.append("Odrzucone: " + "; ".join(f"{r['shelter']} ({r['why']})" for r in rejected_info) + ".")
    if group.get("step_free"):
        reason.append("Trasa bez schodów, schron z wejściem bez schodów.")
    return {"decision": "shelter", "shelter": best, "path": path, "walk_min": round(walk_s / 60, 1),
            "reason": " ".join(reason), "steps": None, "sources": None, "rejected": rejected_info}
