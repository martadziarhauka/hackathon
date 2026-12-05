-- Schemat wspólnej bazy SQLite (agent + mapa + narzędzia)
-- WERSJA ROBOCZA – do ustalenia przez cały zespół

-- Schrony / miejsca schronienia
CREATE TABLE IF NOT EXISTS shelters (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    type        TEXT NOT NULL,      -- 'underground' | 'open_space' | 'elevated' | 'building'
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    capacity    INTEGER NOT NULL,
    occupancy   INTEGER NOT NULL DEFAULT 0,   -- ile osób już skierowano
    status      TEXT NOT NULL DEFAULT 'open', -- 'open' | 'full' | 'closed'
    source      TEXT                          -- skąd dane
);

-- Strefy zagrożenia
CREATE TABLE IF NOT EXISTS hazards (
    id          INTEGER PRIMARY KEY,
    type        TEXT NOT NULL,      -- 'air_raid' | 'flood' | 'chemical' | 'fire' | 'earthquake'
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    radius_m    REAL NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Grupy ludzi do ewakuacji
CREATE TABLE IF NOT EXISTS groups (
    id             INTEGER PRIMARY KEY,
    sector         TEXT,            -- 'Kampus PW' | 'Śródmieście' | 'Powiśle' | 'Most Poniatowskiego'
    lat            REAL NOT NULL,
    lon            REAL NOT NULL,
    people         INTEGER NOT NULL,
    needs          TEXT,            -- np. 'dzieci, wózek'
    has_first_aid  INTEGER NOT NULL DEFAULT 0,
    shelter_id     INTEGER REFERENCES shelters(id),
    route          TEXT,            -- JSON: lista ulic / węzłów
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Obciążenie ulic (krawędzi grafu) – do rozkładania tłoku i mapy cieplnej
CREATE TABLE IF NOT EXISTS edge_load (
    u       INTEGER NOT NULL,       -- węzeł początkowy (id z OSM)
    v       INTEGER NOT NULL,       -- węzeł końcowy
    people  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (u, v)
);

-- Poszkodowani
CREATE TABLE IF NOT EXISTS casualties (
    id               INTEGER PRIMARY KEY,
    lat              REAL NOT NULL,
    lon              REAL NOT NULL,
    description      TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'reported', -- 'reported' | 'helped' | 'in_queue'
    helper_group_id  INTEGER REFERENCES groups(id),
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Osoby zarejestrowane w schronach
CREATE TABLE IF NOT EXISTS people (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    age            INTEGER,
    shelter_id     INTEGER REFERENCES shelters(id),
    condition      TEXT,
    registered_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Powiązania rodzinne
CREATE TABLE IF NOT EXISTS family_links (
    person_a  INTEGER NOT NULL REFERENCES people(id),
    person_b  INTEGER NOT NULL REFERENCES people(id),
    relation  TEXT NOT NULL         -- np. 'matka', 'syn'
);

-- Nadane komunikaty
CREATE TABLE IF NOT EXISTS broadcasts (
    id           INTEGER PRIMARY KEY,
    sector       TEXT NOT NULL,
    language     TEXT NOT NULL DEFAULT 'pl',
    text         TEXT NOT NULL,
    approved_by  TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
