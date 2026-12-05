"""
UMOWA MIĘDZY CZŁONKAMI ZESPOŁU – lista narzędzi agenta.

Każda funkcja ma ustaloną nazwę, argumenty i format wyniku.
Na razie zwracają ATRAPY (przykładowe dane), żeby Osoba 1 mogła
od razu podłączyć agenta. Osoby 2 i 3 podmieniają środek funkcji
na prawdziwy kod – BEZ zmiany nazwy, argumentów i kluczy w wyniku.

Każdy wynik zawiera klucz "source", żeby agent mógł podać źródło.
"""

# ───────────── OSOBA 2: zagrożenia, schrony, trasy ─────────────

def add_hazard(type: str, lat: float, lon: float, radius_m: float) -> dict:
    """Dodaje strefę zagrożenia. type: air_raid | flood | chemical | fire | earthquake"""
    return {"hazard_id": 1, "type": type, "radius_m": radius_m,
            "affected_sectors": ["Powiśle"], "source": "atrapa"}


def report_group(lat: float, lon: float, people: int,
                 needs: str = "", has_first_aid: bool = False) -> dict:
    """Rejestruje grupę ludzi do ewakuacji."""
    return {"group_id": 1, "sector": "Powiśle", "source": "atrapa"}


def find_shelters(lat: float, lon: float, limit: int = 5) -> dict:
    """Najbliższe schrony pasujące do aktywnego zagrożenia, z wolnymi miejscami."""
    return {"shelters": [
        {"id": 1, "name": "Stacja metra Politechnika", "type": "underground",
         "distance_m": 850, "free": 400}],
        "source": "atrapa"}


def assign_evacuation(group_id: int) -> dict:
    """Wybiera schron i trasę dla grupy, uwzględniając zagrożenie i tłok."""
    return {"group_id": group_id,
            "shelter": "Stacja metra Politechnika",
            "route": ["ul. Nowowiejska", "ul. Waryńskiego"],
            "distance_m": 850,
            "occupancy_after": 0.4,
            "reason": "atrapa",
            "source": "atrapa"}


def get_status() -> dict:
    """Zapełnienie schronów i najbardziej zatłoczone ulice."""
    return {"shelters": [{"name": "Stacja metra Politechnika", "occupancy": 0.4}],
            "busiest_streets": ["ul. Nowowiejska"], "source": "atrapa"}


def report_casualty(lat: float, lon: float, description: str) -> dict:
    """Zgłasza poszkodowanego (czerwony punkt na mapie)."""
    return {"casualty_id": 1, "source": "atrapa"}


def assign_helper_group(casualty_id: int) -> dict:
    """Najbliższa grupa, najlepiej z osobą znającą pierwszą pomoc."""
    return {"casualty_id": casualty_id, "group_id": 1, "distance_m": 120,
            "has_first_aid": True, "source": "atrapa"}


def queue_medic(casualty_id: int) -> dict:
    """Dodaje wezwanie do kolejki punktu medycznego (gdy 112 nie działa)."""
    return {"casualty_id": casualty_id, "queue_position": 1, "source": "atrapa"}


def register_person(name: str, age: int, shelter_id: int, condition: str = "") -> dict:
    return {"person_id": 1, "source": "atrapa"}


def link_family(person_a: int, person_b: int, relation: str) -> dict:
    return {"ok": True, "source": "atrapa"}


def find_person(name: str) -> dict:
    """Wyszukiwanie odporne na literówki."""
    return {"matches": [{"person_id": 1, "name": "Kuba Kowalski", "age": 8,
                         "shelter": "Stacja metra Politechnika",
                         "condition": "bez obrażeń"}], "source": "atrapa"}


# ───────────── OSOBA 3: komunikaty, wiedza ─────────────

def broadcast_alert(sector: str, language: str = "pl", simple: bool = False) -> dict:
    """Przygotowuje komunikat dla sektora (syrena + TTS). Wymaga zatwierdzenia operatora."""
    return {"sector": sector, "text": "Uwaga! ... (atrapa)", "audio_file": None,
            "source": "atrapa"}


def get_first_aid(condition: str) -> dict:
    """Kroki pierwszej pomocy z lokalnej bazy wiedzy."""
    return {"steps": ["Sprawdź oddech", "Ułóż w pozycji bocznej"],
            "source": "atrapa"}


def prepare_112_script(casualty_id: int) -> dict:
    """Gotowy tekst zgłoszenia na numer 112."""
    return {"text": "Mężczyzna, około 50 lat, nie reaguje. Róg Tamki i Solca.",
            "source": "atrapa"}
