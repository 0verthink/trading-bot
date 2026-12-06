"""002: bars.trade_date – Handelstag in America/New_York (YYYY-MM-DD).

Auswertungen nach Tagen sollen diese Spalte nutzen, nicht den UTC-Zeitstempel: Eine Tageskerze
ist auf Mitternacht New York datiert, das ist im Winter 05:00Z und im Sommer 04:00Z. Nachbörsliche
Stundenkerzen (z. B. 19:00 ET = 00:00Z) liegen in UTC sogar schon auf dem nächsten Kalendertag.

SQLite kennt keine Zeitzonen-Regeln, daher als Python-Migration. Die Logik ist hier bewusst
dupliziert (nicht aus bot.* importiert), damit die Migration auch bei späteren Code-Änderungen
unverändert dasselbe tut. Neue Zeilen befüllt SQLiteStorage.upsert_bars.
"""

import sqlite3
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


def upgrade(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE bars ADD COLUMN trade_date TEXT")  # in Postgres: DATE
    rows = conn.execute("SELECT rowid, ts FROM bars").fetchall()
    conn.executemany(
        "UPDATE bars SET trade_date = ? WHERE rowid = ?",
        [
            (
                datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
                .replace(tzinfo=UTC)
                .astimezone(NEW_YORK)
                .date()
                .isoformat(),
                rowid,
            )
            for rowid, ts in rows
        ],
    )
    conn.execute("CREATE INDEX idx_bars_trade_date ON bars (symbol, timeframe, trade_date)")
