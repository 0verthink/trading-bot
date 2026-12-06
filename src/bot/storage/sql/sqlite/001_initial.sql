-- 001: Grundschema. Alle Zeitstempel als ISO-8601-Text in UTC: YYYY-MM-DDTHH:MM:SSZ

CREATE TABLE bars (
    symbol       TEXT    NOT NULL,
    timeframe    TEXT    NOT NULL,          -- '1Day' | '1Hour'
    ts           TEXT    NOT NULL,          -- Beginn der Kerze (UTC)
    open         REAL    NOT NULL,
    high         REAL    NOT NULL,
    low          REAL    NOT NULL,
    close        REAL    NOT NULL,
    volume       REAL    NOT NULL,
    trade_count  INTEGER,
    vwap         REAL,
    feed         TEXT    NOT NULL,          -- iex | sip | delayed_sip
    adjustment   TEXT    NOT NULL,          -- raw | split | dividend | all
    fetched_at   TEXT    NOT NULL,
    PRIMARY KEY (symbol, timeframe, ts)
);

CREATE TABLE news (
    id          INTEGER PRIMARY KEY,        -- Alpaca News-ID
    created_at  TEXT    NOT NULL,
    updated_at  TEXT,
    headline    TEXT    NOT NULL,
    summary     TEXT,
    author      TEXT,
    source      TEXT,
    url         TEXT,
    fetched_at  TEXT    NOT NULL
);
CREATE INDEX idx_news_created_at ON news (created_at);

CREATE TABLE news_symbols (
    news_id  INTEGER NOT NULL REFERENCES news (id) ON DELETE CASCADE,
    symbol   TEXT    NOT NULL,
    PRIMARY KEY (news_id, symbol)
);
CREATE INDEX idx_news_symbols_symbol ON news_symbols (symbol);

CREATE TABLE fetch_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job          TEXT    NOT NULL,          -- CLI-Befehl: fetch | daily | backfill
    kind         TEXT    NOT NULL,          -- bars | news
    timeframe    TEXT,                      -- nur bei bars
    mode         TEXT    NOT NULL,          -- backfill | full_refresh | incremental
    symbols      TEXT    NOT NULL,          -- kommasepariert
    range_start  TEXT,
    range_end    TEXT,
    started_at   TEXT    NOT NULL,
    finished_at  TEXT,
    status       TEXT    NOT NULL,          -- running | ok | error | skipped
    rows         INTEGER,
    error        TEXT
);
CREATE INDEX idx_fetch_log_started_at ON fetch_log (started_at);
