# Lokalny Koordynator Ewakuacji
*BEST Hacking League 2026 · tor AI · „Lokalni agenci: Modele Odporne na Kryzys”*

Agent AI działający **w pełni offline**, który podczas ataku rakietowego lub dronowego koordynuje ukrycie się mieszkańców dzielnicy: wybiera **otwarty, niepełny i dostępny** schron w zasięgu czasu, **rozkłada ludzi między schrony**, omija **strefy pożaru, zniszczeń i skażenia**, decyduje, kiedy **lepiej zostać w budynku**, nadaje **komunikaty krok po kroku** (syrena + głos + piktogramy dla osób niesłyszących), pomaga **odnaleźć rodziny** i prowadzi **bezpieczne wyjście ze schronów** po odwołaniu alarmu.

Mapa w telefonie prowadzi każdego do najbliższego schronu – więc wszyscy trafiają do tego samego. Poradnik mówi, *co* robić. Nasz agent mówi, **dokąd dokładnie iść teraz**, na podstawie oficjalnych zaleceń i aktualnej sytuacji.

**Obszar pilotażowy:** Warszawa, od kampusu Politechniki Warszawskiej do Wisły (`core/config.py`).

---

## Szybki start

```bash
# 1. środowisko
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. lokalny model (raz, z internetem)
ollama pull qwen2.5:7b

# 3. dane z OpenStreetMap (raz, z internetem) – graf ulic, schrony, infrastruktura krytyczna, nazwy ulic
python scripts/download_map.py

# 4. baza danych
python main.py --init-db

# 5. agent w terminalu (test)
python main.py --cli
```

### Uruchomienie w JetBrains IDE (ACP + wtyczka Air)
```bash
python scripts/install_acp.py      # dopisuje agenta do ~/.jetbrains/acp.json
```
Potem w IDE: czat AI / Air → wybierz agenta **„Koordynator Ewakuacji”** (w razie potrzeby zrestartuj IDE).
Przykład konfiguracji: `acp.json.example`. Agent komunikuje się po **stdio (JSON-RPC 2.0)**; ważne decyzje (komunikat do ludzi, odwołanie alarmu) operator zatwierdza w oknie IDE (`session/request_permission`).

### Osobne panele WWW: Administrator (lokalnie + hasło) i Zwykły Użytkownik (wspólna baza SQLite)
Panele są **całkowicie rozdzielone**:
- **Panel Administratora (`127.0.0.1:8501`, `ui/dashboard.py`)** jest uruchamiany **tylko lokalnie** i chroniony hasłem (`KOORDYNATOR_ADMIN_PIN`, domyślnie `admin2026`). Administrator wybiera swoją jednostkę lokalną (np. *Kampus PW*, *Akademik Nowowiejska*, *Szkoła Powiśle*, *Osiedle Śródmieście*) i widzi **wyłącznie osoby oraz zgłoszenia ze swojej jednostki** (bez fikcyjnego podglądu zapełnienia wszystkich schronów w mieście przy braku internetu).
- **Panel Mieszkańca (`0.0.0.0:8502`, `ui/user_app.py`)** działa w lokalnej sieci Wi-Fi na telefonach. Mieszkaniec ma dostęp wyłącznie do bezpiecznego zestawu narzędzi doradczych (`USER_TOOL_NAMES`) – **nie może ogłosić ani odwołać alarmu**, a zgłoszone zagrożenia trafiają do kolejki weryfikacji administratora (`pending_reports`).

```bash
# 1. Panel Administratora (TYLKO lokalnie na laptopie + logowanie PIN)
streamlit run ui/dashboard.py --server.port 8501 --server.address 127.0.0.1

# 2. Panel Mieszkańca / na komórkę (w lokalnym Wi-Fi bez internetu)
streamlit run ui/user_app.py --server.port 8502 --server.address 0.0.0.0
```
- **Mapa 100% offline (`ui/offline_map.py`):** oba panele renderują pełną, interaktywną sieć ulic Warszawy z lokalnego pliku `data/map/area.graphml` na własnym `<canvas>` (zero kafelków z internetu, zero CDN, zero zewnętrznych skryptów – działa w trybie samolotowym). Obsługuje przesuwanie, zoom (mysz/dotyk), pełny ekran, koła `ZAKAZ PRZEJŚCIA` i animowane kierunki ewakuacji ze strzałkami.

### Dwupoziomowe decyzje (plan z góry + AI dla nietypowych przypadków)
Mieszkańcy rejestrują się **przed kryzysem** (miejsce, piętro, winda, liczba osób, potrzeby: wózek, senior, dzieci oraz **wolny opis sytuacji zdrowotnej/życiowej**, np. *koncentrator tlenu na prąd, silna klaustrofobia w podziemiach, insulina w lodówce, pies przewodnik, 9. miesiąc ciąży*).
- **Poziom 1 – algorytm deterministyczny (standardowe profile):** po ogłoszeniu alarmu (`set_threat`) system natychmiast wyznacza każdemu plan z góry i pilnuje pul miejsc (zero przepełnień, zero halucynacji).
- **Poziom 2 – Lokalny Agent AI (nietypowe profile i konflikty):** dla osób z otwartym opisem chorób/sprzętu/ograniczeń (`assess_personal_situation`, `list_complex_residents`, `get_resident_profile`) agent czyta profil + lokalne procedury (`data/procedures/szczegolne_potrzeby.md`, `rodzaje_zagrozen.md`), wykrywa sprzeczności (np. brak prądu vs koncentrator tlenu, klaustrofobia vs garaż podziemny, dym na klatce vs alarm, 69-latek na Hożej przy 4-min limicie) i zapisuje indywidualną instrukcję (`save_resident_advice`), widoczną od razu na telefonie. Demo: 10 przykładowych mieszkańców (5 standardowych + 5 nietypowych profili dla AI) w `data/residents_demo.csv`.

### Demo
```bash
python scripts/run_demo.py              # 16 chaotycznych zgłoszeń przez agenta (Ollama)
python scripts/run_demo.py --no-llm     # tryb awaryjny bez modelu (zaplanowane akcje)
```
Scenariusz: `data/scenarios/atak_demo.json` – alarm, plotka, grupy studentów, osoby na wózkach, uderzenie i pożar, zablokowane wejście do metra, skażenie chemiczne (agent sam blokuje podziemia i przekierowuje grupę), rejestracja rodzin, dziecko bez opiekuna, fałszywy alarm, odwołanie alarmu.

### Symulacja „przed i po”
```bash
python scripts/simulate.py              # zwykła mapa vs nasz agent
```
Porównuje: przepełnione schrony, osoby bez miejsca, maks. zapełnienie, czas dojścia, grupy z wózkiem wysłane tam, gdzie nie wejdą.

---

## Jak działa agent

```
operator (IDE / Air)  ──ACP stdio──►  agent/acp_server.py
                                          │
                                   agent/llm.py  ◄──►  Ollama (qwen2.5:7b, lokalnie)
                                          │ tool calling
                         ┌────────────────┼─────────────────────┐
                 tools/evacuation.py  tools/broadcast.py  tools/families.py
                         │                │ samokontrola         │
                 tools/planner.py     audio/ (syrena, TTS,      │
                 tools/routing.py      piktogramy)              │
                         └──────── core/db.py (SQLite) ─────────┘ ◄── ui/dashboard.py
                                          │
                                 agent/blackbox.py → logs/blackbox.jsonl
```

### Narzędzia agenta (`tools/contracts.py`)
| Narzędzie | Co robi |
|---|---|
| `set_threat` | ogłasza alarm i rodzaj ataku z oficjalnego ostrzeżenia: rakieta balistyczna / manewrująca / drony; brak prądu; **automatycznie wyznacza instrukcje dla zarejestrowanych mieszkańców** |
| `add_hazard` | strefa po uderzeniu: miejsce uderzenia, pożar, zawalony budynek, niewybuch, **skażenie chemiczne**; automatycznie przekierowuje grupy |
| `report_shelter_status` | schron otwarty / zamknięty / pełny; przekierowuje grupy |
| `evacuate_group` | rejestruje grupę ludzi (miejsce, liczba, potrzeby), wybiera schron i trasę albo „zostań w budynku” / „uszczelnij pomieszczenie” i nadaje komunikat |
| `broadcast_alert` | **samokontrola** → zatwierdzenie operatora → syrena + głos krok po kroku + piktogramy (PL/EN/UA) |
| `find_shelters`, `get_status`, `what_to_take`, `get_procedure` | podgląd sytuacji oraz odczyt konkretnych plików i sekcji procedur z `data/procedures/*.md` |
| `all_clear` | odwołanie alarmu: wychodzenie **falami**, trasy omijające strefy zagrożenia |
| `assess_personal_situation`, `list_complex_residents`, `get_resident_profile`, `save_resident_advice` | indywidualna analiza AI nietypowych przypadków i zapytań mieszkańców (choroby, sprzęt na prąd, klaustrofobia, piętro, realny czas dojścia) oraz zapis spersonalizowanego planu i trasy na mapę |
| `register_person`, `link_family`, `find_person`, `check_family`, `unaccompanied_minors` | łączenie rodzin |

### Jak agent wybiera schron (`tools/planner.py`)
1. **Skażenie chemiczne w pobliżu** → zostań w budynku, uszczelnij pomieszczenie, **żadnych podziemi**.
2. **Rodzaj ataku → limit czasu dojścia** (balistyczna 4 min, manewrująca 10 min, drony 12 min).
3. Trasa piesza po grafie OSM: **omija strefy zagrożenia**; dla osób na wózku **bez schodów** i wolniejsze tempo.
4. Schron musi być: **otwarty**, mieć **miejsce**, być **właściwego typu**, **dostępny dla grupy** (bez prądu windy nie działają) i **poza strefami zagrożenia**.
5. Ocena: czas marszu + kara za zapełnienie + kara za tłok na trasie + kara za **bliskość infrastruktury krytycznej** (≤ 300 m).
6. Gdy żaden schron nie zmieści całej grupy – **podział grupy**; gdy nic się nie nadaje – **„zostań w budynku”** (zasada dwóch ścian).

### Ograniczanie halucynacji
- Model **nie liczy tras i nie pisze komunikatów** – robią to deterministyczne narzędzia; komunikaty powstają z **szablonów**.
- Każdy wynik narzędzia ma pole `source`, a agent kończy odpowiedź listą **źródeł** (pliki w `data/procedures/` i dokumenty PSP/RCB).
- **Samokontrola** przed każdym komunikatem: alarm aktywny, schron otwarty i nieprzepełniony, właściwy dla zagrożenia, dostępny dla grupy, trasa omija strefy zagrożenia, trasa bez schodów (jeśli trzeba). Błąd → komunikat nie zostaje nadany.
- **Zatwierdzenie operatora** (`session/request_permission` w ACP / okno w IDE) przed ogłoszeniem alarmu (`set_threat`), dodaniem strefy zagrożenia (`add_hazard`), nadaniem komunikatu (`broadcast_alert`) i odwołaniem alarmu (`all_clear`). Zgłoszenia z telefonu mieszkańca trafiają do kolejki `pending_reports` i wymagają zatwierdzenia zalogowanego administratora.
- **Czarna skrzynka**: każde zgłoszenie, wywołanie narzędzia (argumenty + wynik), zatwierdzenie i odpowiedź → `logs/blackbox.jsonl`.

### Automatyczne kopie zapasowe (`core/backup.py`)
- Kopia bazy powstaje przy starcie agenta i **po każdej zmianie stanu**: ogłoszenie alarmu, nowe zagrożenie, zmiana statusu schronu, ewakuacja grupy, komunikat, odwołanie alarmu, zmiana routera, rejestracja osób (najczęściej co 10 s; alarm i odwołanie – zawsze).
- Kopia przez `sqlite3.backup` – spójna także podczas pracy; obok niej kopia czarnej skrzynki. Trzymamy 30 ostatnich kopii w `backups/`.
- Przy starcie baza jest sprawdzana (`PRAGMA quick_check`); **uszkodzona baza jest automatycznie odtwarzana** z ostatniej dobrej kopii (stara trafia do `*.broken`). `--init-db` też najpierw robi kopię.
- Ręcznie: `python main.py --backups` (lista), `python main.py --restore [plik]` (przywrócenie).
- Czasy w bazie zapisujemy w czasie lokalnym (`datetime('now','localtime')`).

---

## Dane

| Dane | Źródło | Plik |
|---|---|---|
| Graf pieszych ulic (ze schodami, mostami) | © OpenStreetMap contributors (ODbL), `osmnx` | `data/map/area.graphml` |
| Stacje metra, garaże podziemne, parki, place | OpenStreetMap | `data/shelters_osm.csv` |
| Schrony / ukrycia / miejsca doraźnego schronienia | mapa PSP „Gdzie się ukryć?” – **wpisywane ręcznie** | `data/shelters_psp.csv` (opcjonalnie) |
| Infrastruktura krytyczna | OpenStreetMap + lista ręczna (współrzędne przybliżone) | `data/critical_osm.csv`, `data/critical_manual.csv` |
| Nazwy ulic (wyszukiwanie miejsc, opis trasy) | OpenStreetMap + lista ręczna (przybliżona) | `data/street_points.csv`, `data/landmarks.csv` |
| Zasady postępowania | PSP, „Alarmowanie i reagowanie w sytuacji zagrożenia z powietrza”, materiał edukacyjny v1 (17.09.2026) – https://www.gov.pl/attachment/00a840e8-3a2c-4c51-89c7-a92aff6bf04b ; „Poradnik bezpieczeństwa” (MON, MSWiA, RCB, 2025) – https://www.gov.pl/attachment/7e0e1e44-4599-429d-8282-c6d42fba6e95 | `data/procedures/*.md` |
| Sygnały alarmowe (ogłoszenie i odwołanie alarmu) | MSWiA, „Alarmowanie i ostrzeganie”, pliki dźwiękowe – https://gov.pl/web/mswia/alarmowanie-i-ostrzeganie ; bez plików generowana jest syrena zastępcza | `audio/siren_alarm.wav`, `audio/siren_all_clear.wav` |
| Scenariusz demo | syntetyczny, 16 zgłoszeń (duplikaty, plotki, szum, fałszywy alarm) | `data/scenarios/atak_demo.json` |

### Materiały pomocnicze i wcześniejsze warianty (nieużywane w bieżącym silniku ewakuacji)
* **Disaster Response Messages (Kaggle):** https://www.kaggle.com/datasets/sidharth178/disaster-response-messages (`data/messages/`) – zbiór referencyjny do projektowania klasyfikacji chaotycznych zgłoszeń
* **Scenariusz demo – powódź (PL):** syntetyczny zbiór 18 zgłoszeń kryzysowych (`data/scenarios/powodz_demo.json`) – wcześniejszy wariant scenariusza (aktualny scenariusz: `data/scenarios/atak_demo.json`)

### Format `data/shelters_psp.csv` (ręcznie z mapy PSP)
```
name,type,kind,lat,lon,capacity,step_free,needs_power,source
Schron ul. Przykładowa 5,underground,schron,52.2200,21.0300,150,0,0,mapa PSP „Gdzie się ukryć?”
```
`type`: `underground` | `building` · `step_free`: 1 = wejście bez schodów · `needs_power`: 1 = bez schodów tylko windą.

### Założenia modelu (parametry, nie oficjalne zalecenia) – `core/config.py`, `core/scenarios.py`
- Limit czasu dojścia: balistyczna 4 min, manewrująca 10 min, drony 12 min.
- Tempo marszu 1,3 m/s; osoby z ograniczoną mobilnością 0,7 m/s.
- Pojemność: metro 800 os., garaż podziemny 1 os./2 m² (50–1000), wartości przybliżone.
- Kara za bliskość infrastruktury krytycznej: ≤ 300 m.
- Skażenie chemiczne: zakaz podziemi w promieniu 3× strefy skażenia (wiele substancji jest cięższych od powietrza – ogólna zasada obrony cywilnej; PSP: zostać w budynku, uszczelnić okna i wentylację).
- Odwołanie alarmu: wychodzenie falami co 3 minuty, najpierw z najbardziej zatłoczonych schronów.

---

## Zakres prototypu

| ✅ Zrealizowane | 🔜 Kolejne kroki |
|---|---|
| ACP po stdio + `acp.json`, zatwierdzanie w IDE | transkrypcja radia (Whisper.cpp) |
| rakieta balistyczna / manewrująca / drony | sieć mesh LoRa, kanał satelitarny |
| omijanie stref pożaru, zniszczeń, niewybuchów | kierowanie rodzin do jednego schronu |
| skażenie chemiczne – zakaz podziemi, uszczelnienie | dane o schronach z API PSP |
| decyzja „zostań w budynku” | |
| dostępność: trasy bez schodów, windy bez prądu | |
| rozkładanie obciążenia + podział grup | |
| infrastruktura krytyczna | |
| komunikaty krok po kroku PL/EN/UA, syrena, piktogramy | |
| samokontrola + czarna skrzynka | |
| odwołanie alarmu i wyjście falami | |
| łączenie rodzin, dzieci bez opiekuna | |
| dwupoziomowe decyzje: plan z góry + lokalne AI dla nietypowych profili | |
| osobne panele WWW: Administrator (`:8501`) i Zwykły Użytkownik (`:8502`) z mapą na żywo | |
| symulacja „przed i po” | |

## Struktura
```
main.py                 start: ACP / --cli / --init-db
agent/                  pętla LLM, serwer ACP, prompt, czarna skrzynka, opisy narzędzi
tools/                  narzędzia agenta (contracts.py = lista), planner, routing
core/                   konfiguracja, baza, geografia offline, zasady scenariuszy, zatwierdzanie
audio/                  syrena, mowa (Piper / macOS say), szablony i piktogramy
ui/dashboard.py         panel administratora (Streamlit, 127.0.0.1:8501, logowanie PIN)
ui/user_app.py          osobny panel zwykłego użytkownika + rejestracja (Streamlit, :8502)
ui/offline_map.py       interaktywna mapa 100% offline na <canvas> z lokalnego grafu OSM
scripts/                pobieranie danych, demo, symulacja, instalacja acp.json
data/                   dane, procedury ze źródłami, scenariusze
tests/                  test protokołu ACP z atrapą modelu
```
