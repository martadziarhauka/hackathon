"""
Wspólna konfiguracja projektu – JEDNO miejsce na granice obszaru, sektory i parametry.
Skrypty, mapa, demo i narzędzia biorą wartości stąd.
Zmiana granic = zmiana tylko tutaj (i ponowne uruchomienie scripts/download_map.py).
"""
import os
from pathlib import Path

# ── Katalogi ──────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = Path(os.environ.get("KOORDYNATOR_DB", DATA / "koordynator.db"))   # testy: osobna baza
GRAPH_PATH = DATA / "map" / "area.graphml"
GRAPH_CACHE = DATA / "map" / "graph_cache.pkl"
LOGS = Path(os.environ.get("KOORDYNATOR_LOGS", ROOT / "logs"))
OUTPUTS = Path(os.environ.get("KOORDYNATOR_OUTPUTS", ROOT / "outputs"))          # komunikaty wizualne (HTML) i wyniki symulacji
AUDIO = ROOT / "audio"
BACKUP_DIR = Path(os.environ.get("KOORDYNATOR_BACKUPS", ROOT / "backups"))       # automatyczne kopie bazy (core/backup.py)
BACKUP_KEEP = 30                    # ile ostatnich kopii trzymać
BACKUP_MIN_INTERVAL_S = 10          # najczęściej co tyle sekund (alarm i odwołanie – zawsze)

# ── Obszar: kampus PW / Pole Mokotowskie → Wisła (Powiśle, M2 CNK i Nowy Świat)
# (lon_min, lat_min, lon_max, lat_max)
BBOX = (20.995, 52.212, 21.050, 52.242)

# Środek i przybliżenie mapy (lat, lon)
MAP_CENTER = (52.227, 21.022)
MAP_ZOOM = 14

# Sektory używane w komunikatach, demo i symulacji (środki – współrzędne przybliżone)
SECTORS = {
    "Kampus PW": (52.2200, 21.0110),
    "Śródmieście": (52.2300, 21.0100),
    "Powiśle": (52.2350, 21.0330),
    "Most Poniatowskiego": (52.2330, 21.0400),
}

# Lokalne jednostki / sieci (administrator widzi WYŁĄCZNIE osoby ze swojej jednostki – bez internetu)
UNITS = ["Kampus PW", "Akademik Nowowiejska", "Szkoła Powiśle", "Osiedle Śródmieście"]
DEFAULT_UNIT = os.environ.get("KOORDYNATOR_ADMIN_UNIT", UNITS[0])
ADMIN_PIN = os.environ.get("KOORDYNATOR_ADMIN_PIN", "admin2026")

# ── Lokalny model językowy ───────────────────────────────────────────────
OLLAMA_MODEL = "qwen2.5:7b"
OLLAMA_OPTIONS = {"temperature": 0.1, "num_ctx": 8192}
OLLAMA_KEEP_ALIVE = "2h"            # model zostaje w pamięci – bez 30–60 s ładowania przy każdym alarmie
MAX_TOOL_ROUNDS = 8                 # ile razy z rzędu agent może wywołać narzędzia w jednej turze

# ── Parametry modelu ewakuacji (ZAŁOŻENIA PROJEKTU – opisane w README) ────
WALK_SPEED_MPS = 1.3                # typowe tempo marszu
REDUCED_SPEED_MPS = 0.7             # osoba starsza / na wózku / ranna
LOAD_K = 300                        # ile osób na odcinku podwaja „koszt” przejścia (tłok)
IN_ZONE_PENALTY = 3                # metr trasy wewnątrz strefy, w której grupa stoi, „kosztuje” x3 → szybciej na zewnątrz
CRITICAL_RADIUS_M = 300             # schron bliżej infrastruktury krytycznej dostaje karę
CRITICAL_PENALTY_MIN = 6            # kara w „minutach” dla takiego schronu
CHEMICAL_UNDERGROUND_BAN_FACTOR = 3 # podziemia zakazane w promieniu (promień skażenia × ten współczynnik)
QUOTA_SHARE = 0.7                   # jaka część wolnych miejsc idzie na kwoty routerów (reszta – sztab)
RELEASE_WAVE_MIN = 3                # odstęp między falami wychodzenia po odwołaniu alarmu

# Dźwięk: ile sekund syreny odtworzyć przed komunikatem głosowym (oficjalny sygnał trwa 3 min).
# Alarm musi grać min. ~12 s, żeby było słychać modulację (wzrost i spadek tonu) –
# początek obu sygnałów brzmi tak samo.
SIREN_SECONDS = {"alarm": 15, "all_clear": 8}
# Ile razy powtórzyć komunikat głosowy (w prawdziwym systemie 2–3, na demo 1)
SPEAK_REPEAT = 1
