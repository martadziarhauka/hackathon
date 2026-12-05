"""
Symulacja „przed i po”: zwykła mapa (każdy do najbliższego schronu) vs nasz agent.

    python scripts/simulate.py                 # 6000 osób, rakieta manewrująca
    python scripts/simulate.py --people 8000 --threat drone --outage

Nie zmienia bazy – działa na kopii stanu w pamięci. Wynik zapisuje do outputs/simulation.json.
"""
import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import BBOX, OUTPUTS  # noqa: E402
from core.db import ensure_db, get_conn  # noqa: E402
from tools.planner import plan_group  # noqa: E402
from tools.routing import Router  # noqa: E402


def make_groups(n_people: int, group_size: int, share_wheelchair: float, seed: int) -> list[dict]:
    rnd = random.Random(seed)
    lon_min, lat_min, lon_max, lat_max = BBOX
    groups, left, gid = [], n_people, 0
    while left > 0:
        size = min(left, group_size)
        wheel = rnd.random() < share_wheelchair
        groups.append({"id": gid, "lat": rnd.uniform(lat_min + 0.002, lat_max - 0.002),
                       "lon": rnd.uniform(lon_min + 0.002, lon_max - 0.006),
                       "people": size, "step_free": int(wheel), "reduced": int(wheel)})
        left -= size
        gid += 1
    return groups


def run(strategy: str, router: Router, groups: list[dict], shelters0: list[dict], threat: str,
        outage: bool) -> dict:
    shelters = [dict(s, occupancy=0) for s in shelters0]
    router.load = {}
    router.set_hazards([])
    assigned = {s["id"]: 0 for s in shelters}
    walk, sheltered, stay, wheel_bad = [], 0, 0, 0
    for g in groups:
        plan = plan_group(router, g, shelters, threat, [], outage, strategy=strategy)
        if plan["decision"] != "shelter":
            stay += g["people"]
            continue
        s = plan["shelter"]
        n = plan.get("people") or g["people"]
        assigned[s["id"]] += n
        if strategy == "agent":
            s["occupancy"] += n
            router.add_load(plan["path"], n)
            if n < g["people"]:
                stay += g["people"] - n      # reszta podzielonej grupy (uproszczenie)
        if g["step_free"] and (router.path_has_steps(plan["path"]) or
                               (not s["step_free"] and (s["needs_power"] and outage or not s["needs_power"]))):
            wheel_bad += 1
        sheltered += n
        walk.append(plan["walk_min"])
    over = {s["name"]: assigned[s["id"]] for s in shelters if assigned[s["id"]] > s["capacity"]}
    no_place = sum(assigned[s["id"]] - s["capacity"] for s in shelters if assigned[s["id"]] > s["capacity"])
    max_fill = max((assigned[s["id"]] / s["capacity"] for s in shelters if assigned[s["id"]]), default=0)
    return {
        "strategy": strategy,
        "overcrowded_shelters": len(over),
        "overcrowded_list": over,
        "people_without_place_at_shelter": no_place,
        "max_fill_percent": round(100 * max_fill),
        "people_sent_to_shelters": sheltered,
        "people_told_to_stay_in_building": stay,
        "mean_walk_min": round(sum(walk) / len(walk), 1) if walk else 0,
        "wheelchair_groups_sent_where_they_cannot_enter": wheel_bad,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--people", type=int, default=6000)
    ap.add_argument("--group", type=int, default=20)
    ap.add_argument("--wheelchair", type=float, default=0.1)
    ap.add_argument("--threat", default="cruise", choices=["ballistic", "cruise", "drone"])
    ap.add_argument("--outage", action="store_true", help="brak prądu (windy nie działają)")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    ensure_db()
    router = Router()
    with get_conn() as conn:
        shelters = [dict(r) for r in conn.execute("SELECT * FROM shelters WHERE type != 'open_space'")]
    for s in shelters:
        s["node"] = router.nearest_node(s["lat"], s["lon"])
        s["status"] = "open"
    groups = make_groups(a.people, a.group, a.wheelchair, a.seed)

    results = [run(st, router, groups, shelters, a.threat, a.outage) for st in ("nearest", "agent")]
    OUTPUTS.mkdir(exist_ok=True)
    out = {"params": vars(a), "results": results}
    (OUTPUTS / "simulation.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    labels = {
        "overcrowded_shelters": "Przepełnione schrony",
        "people_without_place_at_shelter": "Osoby bez miejsca w schronie",
        "max_fill_percent": "Maks. zapełnienie schronu [%]",
        "people_sent_to_shelters": "Osoby skierowane do schronów",
        "people_told_to_stay_in_building": "Osoby: „zostań w budynku”",
        "mean_walk_min": "Średni czas dojścia [min]",
        "wheelchair_groups_sent_where_they_cannot_enter": "Grupy z wózkiem wysłane tam, gdzie nie wejdą",
    }
    print(f"\nSymulacja: {a.people} osób, zagrożenie: {a.threat}, brak prądu: {a.outage}, "
          f"schronów: {len(shelters)}\n")
    print(f"{'':48}{'Zwykła mapa':>14}{'Nasz agent':>14}")
    for k, label in labels.items():
        print(f"{label:48}{results[0][k]!s:>14}{results[1][k]!s:>14}")
    print(f"\nZapisano: {OUTPUTS / 'simulation.json'}")


if __name__ == "__main__":
    main()
