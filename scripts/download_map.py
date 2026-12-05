"""
Jednorazowe pobranie danych z OpenStreetMap (wymaga internetu).
Po uruchomieniu wszystko działa offline.

Tworzy:
  data/map/area.graphml       – graf ulic (trasy piesze)
  data/shelters_osm.csv       – stacje metra, garaże podziemne, parki i place
  data/critical_osm.csv       – infrastruktura krytyczna (urzędy, podstacje, dworce, obiekty wojskowe)
  data/street_points.csv      – punkty wzdłuż nazwanych ulic (wyszukiwanie miejsc i opis trasy)

Źródło: © OpenStreetMap contributors (licencja ODbL)

    python scripts/download_map.py            # wszystko
    python scripts/download_map.py --no-graph # bez ponownego pobierania grafu
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import osmnx as ox  # noqa: E402
import pandas as pd  # noqa: E402

from core.config import BBOX, DATA  # noqa: E402  (granice obszaru – zmieniać tylko w core/config.py)

(DATA / "map").mkdir(parents=True, exist_ok=True)
PL92 = 2180  # układ współrzędnych PL-1992 (metry)

# Publiczne serwery OSM odrzucają (HTTP 406/403) zapytania z domyślnym User-Agentem –
# przedstawiamy się nazwą projektu, jak wymaga polityka OSM
ox.settings.http_user_agent = "LokalnyKoordynatorEwakuacji/1.0 (hackathon BEST Hacking League; PW student project)"
ox.settings.http_referer = "https://github.com/martadziarhauka"
ox.settings.requests_timeout = 90

# Serwery Overpass (dane OSM) – jeśli główny nie odpowiada, próbujemy kolejnych
OVERPASS_SERVERS = [                # pierwszy – ten, który odpowiadał najpewniej
    "https://maps.mail.ru/osm/tools/overpass/api",
    "https://overpass.private.coffee/api",
    "https://overpass-api.de/api",
    "https://overpass.kumi.systems/api",
]


def with_fallback(fn, *args, **kwargs):
    last = None
    for url in OVERPASS_SERVERS:
        ox.settings.overpass_url = url
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if any(k in msg for k in ("Connection", "Max retries", "timed out", "429", "504", "502", "503", "responded", "runtime error",
                                       "406", "403", "Not Acceptable", "Forbidden", "JSONDecode", "Expecting value")):
                print(f"  serwer {url} odmówił ({msg[:120]}), próbuję następnego…")
                last = e
                continue
            raise
    raise last


def download_graph():
    print("Pobieram graf ulic...")
    G = with_fallback(ox.graph_from_bbox, BBOX, network_type="walk")
    ox.save_graphml(G, DATA / "map" / "area.graphml")
    bridges = sum(1 for *_, d in G.edges(data=True) if d.get("bridge"))
    print(f"  węzły: {len(G.nodes)}, krawędzie: {len(G.edges)}, w tym mosty: {bridges}")


def _features(tags):
    try:
        return with_fallback(ox.features_from_bbox, BBOX, tags)
    except Exception as e:  # brak wyników też rzuca wyjątek
        print(f"  brak obiektów dla {tags}: {e}")
        return None


def _points(gdf, min_area_m2=0):
    """Obiekty → punkty (lat, lon) + powierzchnia w m²."""
    proj = gdf.to_crs(PL92)
    df = pd.DataFrame({
        "name": gdf["name"] if "name" in gdf else None,
        "area_m2": proj.geometry.area.round(0),
        "lat": proj.geometry.representative_point().to_crs(4326).y.round(6),
        "lon": proj.geometry.representative_point().to_crs(4326).x.round(6),
    }, index=gdf.index)
    for col in ("addr:street", "addr:housenumber", "wheelchair", "access"):
        df[col] = gdf[col] if col in gdf else None
    return df[df["area_m2"] >= min_area_m2]


def download_shelters():
    print("Pobieram potencjalne miejsca schronienia...")
    frames = []

    gdf = _features({"station": "subway"})
    if gdf is not None:
        metro = _points(gdf).dropna(subset=["name"])
        metro = metro.assign(type="underground", kind="metro", capacity=800,  # PRZYBLIŻENIE
                             step_free=0, needs_power=1)   # bez schodów tylko windą
        frames.append(metro)

    gdf = _features({"parking": "underground"})
    if gdf is not None:
        park = _points(gdf)
        # garaże prywatne (pod blokami, biurowcami) są zamknięte bramą – nie kierujemy tam ludzi
        if "access" in park.columns:
            private = park["access"].fillna("").astype(str).isin(["private", "no", "customers", "residents", "permit"])
            print(f"  garaże podziemne: {len(park)}, w tym prywatne/zamknięte (pominięte): {int(private.sum())}")
            park = park[~private].copy()
        for col in ("addr:street", "addr:housenumber", "name"):
            if col not in park.columns:
                park[col] = None
        street = park["addr:street"].fillna("").astype(str)
        number = park["addr:housenumber"].fillna("").astype(str)
        fallback = ("Garaż podziemny " + street + " " + number).str.strip()
        park["name"] = park["name"].fillna(fallback.where(street != "", "Garaż podziemny"))
        # PRZYBLIŻENIE: 1 osoba na 2 m² rzutu, min. 50, maks. 1000 osób
        cap = (park["area_m2"] / 2).clip(lower=50, upper=1000).fillna(150).astype(int)
        park = park.assign(type="underground", kind="parking", capacity=cap,
                           step_free=1, needs_power=0)    # wjazd dla aut = podjazd bez schodów
        # unikalne nazwy
        park["name"] = park["name"] + park.groupby("name").cumcount().map(lambda i: f" ({i + 1})" if i else "")
        frames.append(park)

    gdf = _features({"leisure": "park"})
    if gdf is not None:
        parks = _points(gdf, min_area_m2=5000).dropna(subset=["name"])
        frames.append(parks.assign(type="open_space", kind="park",
                                   capacity=(parks["area_m2"] / 2).astype(int), step_free=1, needs_power=0))

    gdf = _features({"place": "square"})
    if gdf is not None:
        sq = _points(gdf, min_area_m2=2000).dropna(subset=["name"])
        frames.append(sq.assign(type="open_space", kind="plac",
                                capacity=(sq["area_m2"] / 2).astype(int), step_free=1, needs_power=0))

    df = pd.concat(frames, ignore_index=True).drop_duplicates(subset="name")
    df["source"] = "OpenStreetMap"
    cols = ["name", "type", "kind", "lat", "lon", "capacity", "step_free", "needs_power", "source"]
    df[cols].to_csv(DATA / "shelters_osm.csv", index=False)
    print(df.groupby(["type", "kind"]).size().to_string())
    print(f"Zapisano {len(df)} obiektów do data/shelters_osm.csv")


def download_critical():
    print("Pobieram infrastrukturę krytyczną...")
    frames = []
    for tags, kind in [({"office": "government"}, "government"), ({"building": "government"}, "government"),
                       ({"power": ["substation", "plant"]}, "power"), ({"railway": "station"}, "railway_station"),
                       ({"military": True}, "military"), ({"landuse": "military"}, "military")]:
        gdf = _features(tags)
        if gdf is None:
            continue
        pts = _points(gdf)
        pts["name"] = pts["name"].fillna(kind)
        frames.append(pts.assign(kind=kind))
    if not frames:
        return
    df = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["name", "kind"])
    df["source"] = "OpenStreetMap"
    df[["name", "kind", "lat", "lon", "source"]].to_csv(DATA / "critical_osm.csv", index=False)
    print(f"Zapisano {len(df)} obiektów do data/critical_osm.csv")


def download_street_points(step_m: float = 25):
    """Punkty co ~25 m wzdłuż nazwanych ulic – do wyszukiwania miejsc i opisu trasy."""
    print("Pobieram nazwy ulic...")
    gdf = _features({"highway": True})
    if gdf is None or "name" not in gdf:
        return
    gdf = gdf[gdf["name"].notna() & gdf.geometry.geom_type.isin(["LineString", "MultiLineString"])]
    proj = gdf.to_crs(PL92)
    rows = []
    for name, geom in zip(gdf["name"], proj.geometry):
        lines = getattr(geom, "geoms", [geom])
        for line in lines:
            n = max(1, int(line.length // step_m))
            for i in range(n + 1):
                rows.append((name, line.interpolate(i / n, normalized=True)))
    pts = pd.DataFrame(rows, columns=["name", "geometry"])
    import geopandas as gpd
    g = gpd.GeoDataFrame(pts, geometry="geometry", crs=PL92).to_crs(4326)
    out = pd.DataFrame({"name": g["name"], "lat": g.geometry.y.round(6), "lon": g.geometry.x.round(6)})
    out.drop_duplicates().to_csv(DATA / "street_points.csv", index=False)
    print(f"Zapisano {len(out)} punktów ({out['name'].nunique()} ulic) do data/street_points.csv")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-graph", action="store_true", help="nie pobieraj grafu ulic ponownie")
    a = ap.parse_args()
    if not a.no_graph:
        download_graph()
    download_shelters()
    download_critical()
    download_street_points()
    print("\nGotowe. Teraz: python main.py --init-db")
