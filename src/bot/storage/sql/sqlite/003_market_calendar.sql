-- 003: Marktkalender (aus Alpaca GET /v2/calendar) + View mit Handelsphase je Kerze.
--
-- Ein View statt einer fest gespeicherten Spalte: Verkürzte Handelstage (z. B. Schluss 13:00
-- nach Thanksgiving) werden korrekt eingeordnet, und fehlt der Kalender für einen Tag einmal,
-- zeigt der View 'unknown' statt eines falschen Werts. Der nächste Lauf ergänzt ihn.

CREATE TABLE market_calendar (
    trade_date  TEXT PRIMARY KEY,   -- YYYY-MM-DD (America/New_York)
    open_utc    TEXT NOT NULL,      -- reguläre Eröffnung, UTC
    close_utc   TEXT NOT NULL,      -- regulärer Schluss, UTC (berücksichtigt verkürzte Tage)
    fetched_at  TEXT NOT NULL
);

-- session (nur Stundenkerzen, sonst NULL):
--   pre      Kerze endet vor/mit der Eröffnung
--   regular  Kerze liegt vollständig in der regulären Handelszeit (09:30–16:00 ET bzw. kürzer)
--   post     Kerze beginnt mit/nach dem Schluss
--   mixed    Kerze überlappt Eröffnung oder Schluss (bei 1h-Kerzen: immer die 09:00-ET-Kerze)
--   unknown  kein Kalendereintrag für diesen Handelstag
CREATE VIEW bars_with_session AS
SELECT
    b.*,
    CASE
        WHEN b.timeframe <> '1Hour' THEN NULL
        WHEN c.trade_date IS NULL THEN 'unknown'
        WHEN strftime('%Y-%m-%dT%H:%M:%SZ', b.ts, '+1 hour') <= c.open_utc THEN 'pre'
        WHEN b.ts >= c.close_utc THEN 'post'
        WHEN b.ts >= c.open_utc
             AND strftime('%Y-%m-%dT%H:%M:%SZ', b.ts, '+1 hour') <= c.close_utc THEN 'regular'
        ELSE 'mixed'
    END AS session,
    CASE
        WHEN b.timeframe <> '1Hour' OR c.trade_date IS NULL THEN NULL
        WHEN b.ts >= c.open_utc
             AND strftime('%Y-%m-%dT%H:%M:%SZ', b.ts, '+1 hour') <= c.close_utc THEN 1
        ELSE 0
    END AS is_regular_hours
FROM bars b
LEFT JOIN market_calendar c ON c.trade_date = b.trade_date;
