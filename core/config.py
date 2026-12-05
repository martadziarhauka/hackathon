"""
Wspólna konfiguracja projektu – JEDNO miejsce na granice obszaru i sektory.
Skrypty, mapa, demo i narzędzia biorą wartości stąd.
Zmiana granic = zmiana tylko tutaj (i ponowne uruchomienie scripts/download_map.py).
"""
from pathlib import Path

# Katalogi
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = DATA / "koordynator.db"

# Obszar: kampus PW / Pole Mokotowskie → Wisła (Powiśle, M2 CNK i Nowy Świat)
# (lon_min, lat_min, lon_max, lat_max)
BBOX = (20.995, 52.212, 21.050, 52.242)

# Środek i przybliżenie mapy (lat, lon)
MAP_CENTER = (52.227, 21.022)
MAP_ZOOM = 14

# Sektory używane w komunikatach, demo i ulotkach
SECTORS = ["Kampus PW", "Śródmieście", "Powiśle", "Most Poniatowskiego"]

# Lokalny model językowy
OLLAMA_MODEL = "qwen2.5:7b"
