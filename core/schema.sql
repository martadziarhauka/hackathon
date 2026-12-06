-- Schemat wspólnej bazy SQLite (agent + mapa + narzędzia)

-- Aktualny stan alarmu (zawsze jeden wiersz, id = 1)
CREATE TABLE IF NOT EXISTS alert_state (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    threat       TEXT,                       -- 'ballistic' | 'cruise' | 'drone' | NULL
    phase        TEXT NOT NULL DEFAULT 'none', -- 'none' | 'alarm' | 'all_clear'
    power_outage INTEGER NOT NULL DEFAULT 0, -- 1 = brak prądu (windy nie działają)
    updated_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Schrony / ukrycia / miejsca schronienia
CREATE TABLE IF NOT EXISTS shelters (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    type          TEXT NOT NULL,      -- 'underground' | 'building' | 'open_space'
    kind          TEXT,               -- 'metro' | 'parking' | 'schron' | 'ukrycie' | 'mds' | 'park' ...
    lat           REAL NOT NULL,
    lon           REAL NOT NULL,
    capacity      INTEGER NOT NULL,
    occupancy     INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'open',  -- 'open' | 'full' | 'closed'
    step_free     INTEGER NOT NULL DEFAULT 0,    -- 1 = wejście bez schodów (podjazd / poziom ulicy)
    needs_power   INTEGER NOT NULL DEFAULT 0,    -- 1 = bez schodów tylko windą (nie działa bez prądu)
    near_critical TEXT,                          -- nazwa pobliskiego obiektu infrastruktury krytycznej
    note          TEXT,
    source        TEXT
);

-- Infrastruktura krytyczna (potencjalne cele – unikamy schronów w pobliżu)
CREATE TABLE IF NOT EXISTS critical_sites (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    kind    TEXT,
    lat     REAL NOT NULL,
    lon     REAL NOT NULL,
    source  TEXT
);

-- Strefy zagrożenia (skutki uderzeń)
CREATE TABLE IF NOT EXISTS hazards (
    id          INTEGER PRIMARY KEY,
    type        TEXT NOT NULL,       -- 'strike' | 'fire' | 'collapse' | 'chemical' | 'uxo'
    location    TEXT,
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    radius_m    REAL NOT NULL,
    description TEXT,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Grupy ludzi do ewakuacji
CREATE TABLE IF NOT EXISTS groups (
    id          INTEGER PRIMARY KEY,
    location    TEXT,
    sector      TEXT,
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    people      INTEGER NOT NULL,
    needs       TEXT,
    step_free   INTEGER NOT NULL DEFAULT 0,   -- potrzebuje trasy bez schodów
    reduced     INTEGER NOT NULL DEFAULT 0,   -- wolniejsze tempo
    decision    TEXT,                         -- 'shelter' | 'stay_in_place' | 'stay_sealed'
    shelter_id  INTEGER REFERENCES shelters(id),
    walk_min    REAL,
    route       TEXT,                         -- JSON: [[lat, lon], ...]
    route_nodes TEXT,                         -- JSON: [węzeł, ...] (do zwalniania obciążenia)
    streets     TEXT,                         -- JSON: nazwy ulic po kolei
    reason      TEXT,
    status      TEXT NOT NULL DEFAULT 'reported', -- 'reported' | 'assigned' | 'released'
    unit        TEXT NOT NULL DEFAULT 'Kampus PW', -- lokalna jednostka (uczelnia, akademik, szkoła, osiedle)
    router_id   TEXT,                         -- (historyczne)
    synced      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Obciążenie odcinków grafu (tłok, mapa cieplna)
CREATE TABLE IF NOT EXISTS edge_load (
    u       TEXT NOT NULL,
    v       TEXT NOT NULL,
    people  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (u, v)
);

-- Osoby zarejestrowane w schronach
CREATE TABLE IF NOT EXISTS people (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    age            INTEGER,
    shelter_id     INTEGER REFERENCES shelters(id),
    condition      TEXT,
    registered_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Powiązania rodzinne
CREATE TABLE IF NOT EXISTS family_links (
    person_a  INTEGER NOT NULL REFERENCES people(id),
    person_b  INTEGER NOT NULL REFERENCES people(id),
    relation  TEXT NOT NULL
);

-- Nadane komunikaty
CREATE TABLE IF NOT EXISTS broadcasts (
    id           INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL,                -- 'alarm' | 'stay' | 'chemical' | 'all_clear'
    group_id     INTEGER REFERENCES groups(id),
    sector       TEXT,
    language     TEXT NOT NULL DEFAULT 'pl',
    text         TEXT NOT NULL,
    steps        TEXT,                         -- JSON: [{"icon": ..., "text": ...}, ...]
    sources      TEXT,                         -- JSON: lista źródeł
    approved     INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Mieszkańcy zarejestrowani wcześniej (przed kryzysem) – dostają osobistą instrukcję w telefonie
CREATE TABLE IF NOT EXISTS residents (
    id           INTEGER PRIMARY KEY,
    code         TEXT NOT NULL UNIQUE,       -- krótki kod do otwarcia „Mojej instrukcji”
    name         TEXT NOT NULL,
    location     TEXT NOT NULL,              -- gdzie zwykle przebywa (dom, akademik, uczelnia)
    lat          REAL NOT NULL,
    lon          REAL NOT NULL,
    people       INTEGER NOT NULL DEFAULT 1, -- ile osób w gospodarstwie / pod opieką
    needs        TEXT,                       -- standardowe: „wózek”, „senior”, „dzieci”
    age_info     TEXT,                       -- np. „74 lata” albo „rodzice + dzieci 2 i 6 l.”
    floor        INTEGER NOT NULL DEFAULT 0, -- piętro (0 = parter)
    has_elevator INTEGER NOT NULL DEFAULT 0, -- 1 = w budynku jest winda
    details      TEXT,                       -- wolny opis (choroby, leki, sprzęt na prąd, klaustrofobia...) → AI
    ai_advice    TEXT,                       -- JSON ze spersonalizowanym planem od lokalnego agenta AI
    unit         TEXT NOT NULL DEFAULT 'Kampus PW', -- jednostka lokalna (dom, szkoła, uczelnia, akademik)
    group_id     INTEGER REFERENCES groups(id),
    router_id    TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Zgłoszenia mieszkańców oczekujące na weryfikację i zatwierdzenie przez administratora
CREATE TABLE IF NOT EXISTS pending_reports (
    id            INTEGER PRIMARY KEY,
    unit          TEXT NOT NULL DEFAULT 'Kampus PW',
    reporter_code TEXT,
    location      TEXT NOT NULL,
    threat_type   TEXT NOT NULL,
    description   TEXT,
    status        TEXT NOT NULL DEFAULT 'pending', -- 'pending' | 'approved' | 'rejected'
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Routery Wi-Fi (sieć kryzysowa bez internetu) w znanych miejscach
CREATE TABLE IF NOT EXISTS routers (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    lat        REAL NOT NULL,
    lon        REAL NOT NULL,
    online     INTEGER NOT NULL DEFAULT 1,  -- 1 = ma łączność ze sztabem
    last_sync  TEXT
);

-- Kwoty miejsc: ile osób dany router może skierować do danego schronu.
-- Niezużyta kwota jest zarezerwowana – dzięki temu router odcięty od sztabu
-- może dalej kierować ludzi bez ryzyka przepełnienia schronu.
CREATE TABLE IF NOT EXISTS quotas (
    router_id   TEXT NOT NULL REFERENCES routers(id),
    shelter_id  INTEGER NOT NULL REFERENCES shelters(id),
    quota       INTEGER NOT NULL,
    used        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (router_id, shelter_id)
);
