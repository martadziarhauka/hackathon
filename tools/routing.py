"""
Trasy piesze po grafie ulic z OpenStreetMap – działa offline.

Waga odcinka = czas przejścia × kara za tłok.
Odcinki w strefach zagrożenia są zablokowane, a dla osób potrzebujących
trasy bez schodów – także odcinki ze schodami.
"""
import math
import pickle

import networkx as nx
import numpy as np

from core.config import GRAPH_CACHE, GRAPH_PATH, LOAD_K, IN_ZONE_PENALTY
from core.geo import haversine_m, streets_along


def _is_steps(highway) -> bool:
    return "steps" in str(highway)


def _load_graph() -> nx.DiGraph:
    """Wczytuje graf (z pamięci podręcznej, jeśli jest aktualna)."""
    if GRAPH_CACHE.exists() and GRAPH_CACHE.stat().st_mtime >= GRAPH_PATH.stat().st_mtime:
        with open(GRAPH_CACHE, "rb") as f:
            return pickle.load(f)

    raw = nx.read_graphml(GRAPH_PATH)
    G = nx.DiGraph()
    for n, d in raw.nodes(data=True):
        G.add_node(n, lat=float(d["y"]), lon=float(d["x"]))
    for u, v, d in raw.edges(data=True):
        length = float(d.get("length", 0) or 0)
        if G.has_edge(u, v) and G[u][v]["length"] <= length:
            continue                                   # z równoległych odcinków bierzemy krótszy
        G.add_edge(u, v, length=length, steps=_is_steps(d.get("highway")),
                   bridge=str(d.get("bridge", "None")) != "None", name=d.get("name"))
    try:
        with open(GRAPH_CACHE, "wb") as f:
            pickle.dump(G, f)
    except OSError:
        pass
    return G


class Router:
    def __init__(self):
        self.G = _load_graph()
        self.nodes = list(self.G.nodes)
        self.lat = np.array([self.G.nodes[n]["lat"] for n in self.nodes])
        self.lon = np.array([self.G.nodes[n]["lon"] for n in self.nodes])
        self.load: dict[tuple[str, str], int] = {}       # ile osób skierowano przez odcinek
        self.blocked: dict[tuple[str, str], set] = {}    # odcinek → id stref zagrożenia
        self._edge_mid = {(u, v): ((self.G.nodes[u]["lat"] + self.G.nodes[v]["lat"]) / 2,
                                   (self.G.nodes[u]["lon"] + self.G.nodes[v]["lon"]) / 2)
                          for u, v in self.G.edges}

    # ── Punkty ────────────────────────────────────────────────────────────
    def nearest_node(self, lat: float, lon: float) -> str:
        dlat = np.radians(self.lat - lat)
        dlon = np.radians(self.lon - lon) * math.cos(math.radians(lat))
        return self.nodes[int(np.argmin(dlat ** 2 + dlon ** 2))]

    def coords(self, node: str) -> tuple[float, float]:
        d = self.G.nodes[node]
        return d["lat"], d["lon"]

    # ── Strefy zagrożenia ─────────────────────────────────────────────────
    def set_hazards(self, hazards: list[dict]) -> None:
        """hazards: [{'id', 'lat', 'lon', 'radius_m'}, ...] – blokuje odcinki w tych strefach."""
        self.blocked = {}
        for i, h in enumerate(hazards):
            hid = h.get("id", f"h{i}")
            # szybkie zawężenie prostokątem, potem dokładna odległość
            dlat = h["radius_m"] / 111_000
            dlon = dlat / math.cos(math.radians(h["lat"]))
            for e, (mlat, mlon) in self._edge_mid.items():
                if abs(mlat - h["lat"]) <= dlat and abs(mlon - h["lon"]) <= dlon:
                    if haversine_m(mlat, mlon, h["lat"], h["lon"]) <= h["radius_m"]:
                        self.blocked.setdefault(e, set()).add(hid)

    def in_hazard(self, lat: float, lon: float, hazards: list[dict]) -> dict | None:
        for h in hazards:
            if haversine_m(lat, lon, h["lat"], h["lon"]) <= h["radius_m"]:
                return h
        return None

    def hazards_at(self, lat: float, lon: float, hazards: list[dict]) -> set:
        return {h.get("id") for h in hazards
                if haversine_m(lat, lon, h["lat"], h["lon"]) <= h["radius_m"]}

    # ── Obciążenie (tłok) ─────────────────────────────────────────────────
    def add_load(self, path: list[str], people: int) -> None:
        for u, v in zip(path, path[1:]):
            self.load[(u, v)] = self.load.get((u, v), 0) + people

    def remove_load(self, path: list[str], people: int) -> None:
        for u, v in zip(path, path[1:]):
            self.load[(u, v)] = max(0, self.load.get((u, v), 0) - people)

    # ── Szukanie tras ─────────────────────────────────────────────────────
    def _weight(self, speed: float, step_free: bool, exit_from: set):
        blocked, load = self.blocked, self.load

        def w(u, v, d):
            hz = blocked.get((u, v))
            if hz and not hz <= exit_from:      # wolno tylko wychodzić ze strefy, w której się jest
                return None
            if step_free and d["steps"]:
                return None
            cost = d["length"] / speed * (1 + load.get((u, v), 0) / LOAD_K)
            # w strefie, w której grupa stoi: każdy metr liczy się x5 → najkrótsza droga NA ZEWNĄTRZ,
            # a nie spacer wzdłuż pożaru w stronę schronu
            return cost * IN_ZONE_PENALTY if hz else cost
        return w

    def reachable(self, source: str, speed: float, step_free: bool, max_seconds: float,
                  exit_from: set | None = None):
        """Wszystkie węzły osiągalne w max_seconds: (czasy, ścieżki).

        exit_from – id stref, w których stoi grupa (może przez nie wyjść, ale nie wejść w inne).
        """
        return nx.single_source_dijkstra(self.G, source, cutoff=max_seconds,
                                         weight=self._weight(speed, step_free, exit_from or set()))

    def path_length_m(self, path: list[str]) -> float:
        return sum(self.G[u][v]["length"] for u, v in zip(path, path[1:]))

    def path_coords(self, path: list[str], step: int = 1) -> list[list[float]]:
        pts = [list(self.coords(n)) for n in path[::step]]
        if path and (len(path) - 1) % step:
            pts.append(list(self.coords(path[-1])))
        return [[round(a, 6), round(b, 6)] for a, b in pts]

    def path_streets(self, path: list[str]) -> list[str]:
        """Nazwy ulic wzdłuż trasy: z danych OSM o ulicach + nazwy odcinków grafu."""
        names = streets_along([tuple(c) for c in self.path_coords(path)])
        if names:
            return names
        out = []
        for u, v in zip(path, path[1:]):
            n = self.G[u][v].get("name")
            if n and (not out or out[-1] != n):
                out.append(n)
        return out

    def path_crosses(self, path: list[str], hazards: list[dict]) -> dict | None:
        """Czy trasa wchodzi w strefę zagrożenia (samokontrola).
        Strefy, w których trasa się zaczyna, są pomijane – z nich trzeba wyjść."""
        if not path:
            return None
        start = self.hazards_at(*self.coords(path[0]), hazards)
        for n in path:
            lat, lon = self.coords(n)
            for h in hazards:
                if h.get("id") in start:
                    continue
                if haversine_m(lat, lon, h["lat"], h["lon"]) <= h["radius_m"]:
                    return h
        return None

    def path_has_steps(self, path: list[str]) -> bool:
        return any(self.G[u][v]["steps"] for u, v in zip(path, path[1:]))


_router: Router | None = None


def get_router() -> Router:
    global _router
    if _router is None:
        _router = Router()
    return _router
