"""
Zasady postępowania dla rodzajów zagrożeń – JEDNO miejsce, z którego korzysta agent.

Każda instrukcja ma klucz źródła (SOURCES), żeby agent zawsze mógł wskazać,
skąd pochodzi zalecenie. Wartości liczbowe oznaczone jako ZAŁOŻENIE są parametrami
modelu (opisanymi w README), a nie oficjalnymi zaleceniami.
"""

# ── Źródła ────────────────────────────────────────────────────────────────
SOURCES = {
    "psp_air": {
        "title": "PSP, „Alarmowanie i reagowanie w sytuacji zagrożenia z powietrza”, "
                 "materiał edukacyjny v1 (17.09.2026)",
        "url": "https://www.gov.pl/attachment/00a840e8-3a2c-4c51-89c7-a92aff6bf04b",
        "file": "data/procedures/atak_z_powietrza.md",
    },
    "poradnik": {
        "title": "MON, MSWiA, RCB, „Poradnik bezpieczeństwa” (2025)",
        "url": "https://www.gov.pl/attachment/7e0e1e44-4599-429d-8282-c6d42fba6e95",
        "file": "data/procedures/co_zabrac.md",
    },
    "model": {
        "title": "Założenie projektu (parametr modelu, opisany w README)",
        "url": None,
        "file": "README.md",
    },
}


def cite(*keys: str, section: str | None = None) -> list[str]:
    out = []
    for k in keys:
        s = SOURCES[k]
        txt = s["title"] + (f", {section}" if section else "")
        out.append(txt + (f" – {s['url']}" if s["url"] else "") + f" [{s['file']}]")
    return out


# ── Rodzaje ataku (operator wybiera na podstawie oficjalnego ostrzeżenia) ──
# time_budget_min – ile minut marszu dopuszczamy do schronu (ZAŁOŻENIE projektu)
THREATS = {
    "ballistic": {
        "label": "rakieta balistyczna",
        "time_budget_min": 4,
        "allowed_types": ["underground", "building"],
    },
    "cruise": {
        "label": "rakieta manewrująca",
        "time_budget_min": 10,
        "allowed_types": ["underground", "building"],
    },
    "drone": {
        "label": "drony",
        "time_budget_min": 12,
        "allowed_types": ["underground", "building"],
    },
}

# ── Skutki uderzenia / strefy zagrożenia na mapie ─────────────────────────
HAZARDS = {
    "strike": {"label": "miejsce ataku / uderzenia", "default_radius_m": 200},
    "fire": {"label": "pożar", "default_radius_m": 150},
    "collapse": {"label": "zawalony / uszkodzony budynek", "default_radius_m": 100},
    "uxo": {"label": "niewybuch / podejrzany przedmiot", "default_radius_m": 150},
    "chemical": {"label": "skażenie chemiczne / gaz", "default_radius_m": 400},
    "flood": {"label": "powódź / zalanie", "default_radius_m": 250},
    "radiation": {"label": "zagrożenie radiacyjne", "default_radius_m": 500},
}

# ── Instrukcje krok po kroku (parafraza źródeł) ───────────────────────────
# icon – kod piktogramu dla komunikatu wizualnego (patrz audio/templates.py)

WHAT_TO_TAKE = {
    "text": "dokumenty, leki, telefon i powerbank, latarkę; plecak ewakuacyjny tylko, "
            "jeśli masz go pod ręką i nie opóźni wyjścia",
    "sources": cite("psp_air", section="rozdz. 4") + cite("poradnik"),
}

STAY_IN_PLACE = {
    "steps": [
        {"icon": "building", "text": "Zostań w budynku. Nie wychodź na zewnątrz."},
        {"icon": "walls", "text": "Przejdź do pomieszczenia w środku budynku, przy ścianach nośnych – "
                                  "między tobą a ulicą co najmniej dwie ściany."},
        {"icon": "no_window", "text": "Trzymaj się z dala od okien i ścian zewnętrznych."},
        {"icon": "no_elevator", "text": "Nie korzystaj z windy."},
        {"icon": "radio", "text": "Słuchaj komunikatów. Nie wychodź, zanim alarm zostanie odwołany."},
    ],
    "sources": cite("psp_air", section="rozdz. 3–4"),
}

OUTDOORS_NO_SHELTER = {
    "steps": [
        {"icon": "stairs_down", "text": "Wejdź do najbliższej osłony: najniższa kondygnacja budynku, "
                                        "piwnica, garaż podziemny lub przejście podziemne."},
        {"icon": "drop", "text": "Na otwartym terenie, gdy usłyszysz wybuch: połóż się na ziemi, "
                                 "najlepiej w zagłębieniu, i osłoń głowę."},
    ],
    "sources": cite("psp_air", section="rozdz. 3"),
}

CHEMICAL_SEALED = {
    "steps": [
        {"icon": "building", "text": "Zostań w budynku. Nie schodź do piwnic ani podziemi."},
        {"icon": "window_closed", "text": "Zamknij i uszczelnij okna, drzwi i otwory wentylacyjne."},
        {"icon": "no_fan", "text": "Wyłącz klimatyzację i wentylację."},
        {"icon": "up", "text": "Jeśli możesz, przejdź na wyższe piętro."},
        {"icon": "radio", "text": "Czekaj na komunikaty służb."},
    ],
    # Zasada o piwnicach / wyższych piętrach to ogólna zasada obrony cywilnej
    # (wiele substancji toksycznych jest cięższych od powietrza) – opisana w README.
    "sources": cite("psp_air", section="rozdz. 5 i 7") + cite("model"),
}

ALL_CLEAR_STEPS = {
    "steps": [
        {"icon": "wait", "text": "Wychodź dopiero, gdy twój sektor zostanie wywołany."},
        {"icon": "warning", "text": "Uważaj na uszkodzone budynki, pożary i zerwane linie energetyczne."},
        {"icon": "no_touch", "text": "Nie dotykaj podejrzanych przedmiotów – odsuń się i zgłoś je."},
        {"icon": "radio", "text": "Nadal słuchaj poleceń służb."},
    ],
    "sources": cite("psp_air", section="rozdz. 4 i 7"),
}


def allowed_types(threat: str | None) -> list[str]:
    return THREATS.get(threat or "", {}).get("allowed_types", ["underground", "building"])


def time_budget_min(threat: str | None) -> float:
    return THREATS.get(threat or "", {}).get("time_budget_min", 10)
