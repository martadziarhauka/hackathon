"""
Jednorazowe pobranie danych z OpenStreetMap (wymaga internetu).
Po uruchomieniu wszystko działa offline.

Tworzy:
  data/map/area.graphml      – graf ulic (trasy piesze)
  data/shelters_osm.csv      – stacje metra, parki, place z OSM

Źródło: © OpenStreetMap contributors (licencja ODbL)
"""
from pathlib import Path

import osmnx as ox
import pandas as pd

# Obszar: kampus PW / Pole Mokotowskie → Wisła (Powiśle)
# (lewo, dół, prawo, góra) = (lon_min, lat_min, lon_max, lat_max)
BBOX = (20.995, 52.212, 21.045, 52.236)

DATA = Path(__file__).resolve().parent.parent / "data"
(DATA / "map").mkdir(parents=True, exist_ok=True)


def download_graph():
    print("Pobieram graf ulic...")
    G = ox.graph_from_bbox(BBOX, network_type="walk")
    ox.save_graphml(G, DATA / "map" / "area.graphml")
    bridges = sum(1 for *_, d in G.edges(data=True) if d.get("bridge"))
    print(f"  węzły: {len(G.nodes)}, krawędzie: {len(G.edges)}, w tym mosty: {bridges}")


def features(tags, shelter_type, min_area_m2=0):
    """Pobiera obiekty z OSM i zwraca je jako punkty (schrony)."""
    try:
        gdf = ox.features_from_bbox(BBOX, tags)
    except Exception as e:  # brak wyników też rzuca wyjątek
        print(f"  brak obiektów dla {tags}: {e}")
        return pd.DataFrame()

    proj = gdf.to_crs(2180)  # układ PL-1992, metry
    area = proj.geometry.area
    pts = proj.geometry.representative_point().to_crs(4326)

    df = pd.DataFrame({
        "name": gdf.get("name", pd.Series(index=gdf.index, dtype=str)),
        "type": shelter_type,
        "lat": pts.y.round(6),
        "lon": pts.x.round(6),
        "area_m2": area.round(0),
    })
    df = df[df["name"].notna()]
    df = df[df["area_m2"] >= min_area_m2]
    return df


def download_shelters():
    print("Pobieram potencjalne miejsca schronienia...")
    metro = features({"station": "subway"}, "underground")
    metro["capacity"] = 800  # PRZYBLIŻENIE – opisać w dokumentacji

    parks = features({"leisure": "park"}, "open_space", min_area_m2=5000)
    squares = features({"place": "square"}, "open_space", min_area_m2=2000)
    open_sp = pd.concat([parks, squares])
    # PRZYBLIŻENIE: 1 osoba na 2 m² – opisać w dokumentacji
    open_sp["capacity"] = (open_sp["area_m2"] / 2).astype(int)

    df = pd.concat([metro, open_sp], ignore_index=True)
    df = df.drop_duplicates(subset="name").drop(columns="area_m2")
    df["source"] = "OpenStreetMap"
    df.to_csv(DATA / "shelters_osm.csv", index=False)
    print(df.to_string(index=False))
    print(f"\nZapisano {len(df)} obiektów do data/shelters_osm.csv")


if __name__ == "__main__":
    download_graph()
    download_shelters()
