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


def _point_to_segment_m(plat: float, plon: float, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Dokładna odległość [m] punktu od odcinka (lokalna projekcja metryczna)."""
    cos_lat = math.cos(math.radians(plat))
    m_lat = 111_132.0
    m_lon = 111_320.0 * cos_lat
    x1, y1 = (lon1 - plon) * m_lon, (lat1 - plat) * m_lat
    x2, y2 = (lon2 - plon) * m_lon, (lat2 - plat) * m_lat
    dx, dy = x2 - x1, y2 - y1
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= 1e-9:
        return math.hypot(x1, y1)
    t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / seg_len2))
    px, py = x1 + t * dx, y1 + t * dy
    return math.hypot(px, py)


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
        self._edge_seg = {(u, v): (self.G.nodes[u]["lat"], self.G.nodes[u]["lon"],
                                   self.G.nodes[v]["lat"], self.G.nodes[v]["lon"])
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
    def set_hazards(self, hazards: list[dict], margin_m: float = 5.0) -> None:
        """hazards: [{'id', 'lat', 'lon', 'radius_m'}, ...] – blokuje WSZYSTKIE odcinki
        przecinające koło zagrożenia (dokładna odległość punkt–odcinek + bufor bezpieczeństwa)."""
        self.blocked = {}
        for i, h in enumerate(hazards):
            hid = h.get("id", f"h{i}")
            hlat, hlon = h["lat"], h["lon"]
            eff_r = float(h["radius_m"]) + margin_m
            # szybkie zawężenie prostokątem z zapasem na długość odcinka
            dlat = (eff_r + 350.0) / 111_000
            dlon = dlat / math.cos(math.radians(hlat))
            for e, (lat1, lon1, lat2, lon2) in self._edge_seg.items():
                if (max(lat1, lat2) < hlat - dlat or min(lat1, lat2) > hlat + dlat
                        or max(lon1, lon2) < hlon - dlon or min(lon1, lon2) > hlon + dlon):
                    continue
                if _point_to_segment_m(hlat, hlon, lat1, lon1, lat2, lon2) <= eff_r:
                    self.blocked.setdefault(e, set()).add(hid)

    def in_hazard(self, lat: float, lon: float, hazards: list[dict]) -> dict | None:
        for h in hazards:
            if haversine_m(lat, lon, h["lat"], h["lon"]) <= h["radius_m"]:
                return h
        return None

    def hazards_at(self, lat: float, lon: float, hazards: list[dict]) -> set:
        return {h.get("id") for h in hazards
                if h.get("type") not in ("chemical", "radiation")
                and haversine_m(lat, lon, h["lat"], h["lon"]) <= h["radius_m"]}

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
        """Czy jakikolwiek odcinek lub węzeł trasy przecina koło strefy zagrożenia (samokontrola).
        Strefy, w których trasa się zaczyna, są pomijane (poza skażeniem chemicznym – tam zakaz ruchu)."""
        if not path:
            return None
        start_lat, start_lon = self.coords(path[0])
        start = {h.get("id") for h in hazards
                 if h.get("type") != "chemical"
                 and haversine_m(start_lat, start_lon, h["lat"], h["lon"]) <= h["radius_m"]}
        if len(path) == 1:
            for h in hazards:
                if h.get("id") in start:
                    continue
                if haversine_m(start_lat, start_lon, h["lat"], h["lon"]) <= h["radius_m"]:
                    return h
            return None
        for u, v in zip(path, path[1:]):
            lat1, lon1 = self.coords(u)
            lat2, lon2 = self.coords(v)
            for h in hazards:
                if h.get("id") in start:
                    continue
                if _point_to_segment_m(h["lat"], h["lon"], lat1, lon1, lat2, lon2) <= h["radius_m"]:
                    return h
        return None

    def escape_route_outside(self, lat: float, lon: float, hazards: list[dict],
                             speed: float = 1.3, step_free: bool = False,
                             safe_margin_m: float = 60.0) -> tuple[list[str], tuple[float, float], float] | None:
        """Wyznacza najkrótszą bezpieczną trasę pieszą WYPROWADZAJĄCĄ osobę poza wszystkie strefy
        zagrożenia (np. ewakuacja na zewnątrz z budynku w strefie pożaru)."""
        src = self.nearest_node(lat, lon)
        exit_from = self.hazards_at(lat, lon, hazards)
        cost, paths = self.reachable(src, speed, step_free, 900, exit_from=exit_from)
        best = None
        for node, p_nodes in paths.items():
            if len(p_nodes) < 2:
                continue
            nlat, nlon = self.coords(node)
            # punkt końcowy musi leżeć poza każdą strefą zagrożenia (+ margines bezpieczeństwa)
            if any(haversine_m(nlat, nlon, h["lat"], h["lon"]) <= h["radius_m"] + safe_margin_m for h in hazards):
                continue
            dist_m = self.path_length_m(p_nodes)
            if dist_m < 40:
                continue
            if best is None or cost[node] < best[0]:
                best = (cost[node], p_nodes, (nlat, nlon), dist_m)
        if best is None:
            return None
        _, p_nodes, end_pt, dist_m = best
        return p_nodes, end_pt, round(dist_m / speed / 60, 1)

    def path_has_steps(self, path: list[str]) -> bool:
        return any(self.G[u][v]["steps"] for u, v in zip(path, path[1:]))


_router: Router | None = None


def get_router() -> Router:
    global _router
    if _router is None:
        _router = Router()
    return _router
