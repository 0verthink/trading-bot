"""SQLite-Implementierung der Repositories."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from bot.models import (
    Bar,
    FetchLogEntry,
    FetchLogRecord,
    FetchStatus,
    NewsItem,
    Timeframe,
    TradingSession,
)
from bot.storage.migrations import migrate
from bot.storage.repository import UpsertResult
from bot.timeutil import MARKET_TZ, from_db, to_db, trade_date, utcnow

# Upsert-Syntax (ON CONFLICT ... DO UPDATE) ist in Postgres identisch.
_UPSERT_BAR = """
INSERT INTO bars (symbol, timeframe, ts, trade_date, open, high, low, close, volume, trade_count,
                  vwap, feed, adjustment, fetched_at)
VALUES (:symbol, :timeframe, :ts, :trade_date, :open, :high, :low, :close, :volume, :trade_count,
        :vwap, :feed, :adjustment, :fetched_at)
ON CONFLICT (symbol, timeframe, ts) DO UPDATE SET
    trade_date = excluded.trade_date,
    open = excluded.open, high = excluded.high, low = excluded.low, close = excluded.close,
    volume = excluded.volume, trade_count = excluded.trade_count, vwap = excluded.vwap,
    feed = excluded.feed, adjustment = excluded.adjustment, fetched_at = excluded.fetched_at
"""

_UPSERT_NEWS = """
INSERT INTO news (id, created_at, updated_at, headline, summary, author, source, url, fetched_at)
VALUES (:id, :created_at, :updated_at, :headline, :summary, :author, :source, :url, :fetched_at)
ON CONFLICT (id) DO UPDATE SET
    created_at = excluded.created_at, updated_at = excluded.updated_at,
    headline = excluded.headline, summary = excluded.summary, author = excluded.author,
    source = excluded.source, url = excluded.url, fetched_at = excluded.fetched_at
"""

_CHUNK = 500  # Grenze für IN (...) Parameter


class SQLiteStorage:
    def __init__(self, path: Path | str, market_tz: ZoneInfo = MARKET_TZ) -> None:
        self.market_tz = market_tz
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 30000")
        if str(path) != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")

    @classmethod
    def open(cls, path: Path | str, market_tz: ZoneInfo = MARKET_TZ) -> SQLiteStorage:
        """Öffnet die DB und wendet ausstehende Migrationen an."""
        storage = cls(path, market_tz)
        migrate(storage.conn)
        return storage

    def close(self) -> None:
        self.conn.close()

    def backup_to(self, target: Path) -> None:
        """Konsistenter Snapshot über die SQLite-Backup-API (auch während Schreibzugriffen)."""
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        dest = sqlite3.connect(str(tmp))
        try:
            self.conn.backup(dest)
        finally:
            dest.close()
        tmp.replace(target)  # atomar: nie eine halbe Sicherung unter dem finalen Namen

    # ------------------------------------------------------------------ bars

    def upsert_bars(self, bars: Sequence[Bar], *, feed: str, adjustment: str) -> UpsertResult:
        if not bars:
            return UpsertResult(0, 0)
        fetched_at = to_db(utcnow())
        rows = [
            {
                "symbol": b.symbol,
                "timeframe": str(b.timeframe),
                "ts": to_db(b.ts),
                "trade_date": trade_date(b.ts, self.market_tz).isoformat(),
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "trade_count": b.trade_count,
                "vwap": b.vwap,
                "feed": feed,
                "adjustment": adjustment,
                "fetched_at": fetched_at,
            }
            for b in bars
        ]
        with self.conn:
            existing = self._count_existing_bars(rows)
            self.conn.executemany(_UPSERT_BAR, rows)
        unique = len({(r["symbol"], r["timeframe"], r["ts"]) for r in rows})
        return UpsertResult(inserted=unique - existing, updated=existing)

    def _count_existing_bars(self, rows: list[dict[str, Any]]) -> int:
        keys = {(r["symbol"], r["timeframe"], r["ts"]) for r in rows}
        found = 0
        key_list = list(keys)
        for i in range(0, len(key_list), _CHUNK):
            chunk = key_list[i : i + _CHUNK]
            placeholders = ",".join("(?,?,?)" for _ in chunk)
            params = [v for key in chunk for v in key]
            found += self.conn.execute(
                "SELECT COUNT(*) FROM bars "
                f"WHERE (symbol, timeframe, ts) IN (VALUES {placeholders})",
                params,
            ).fetchone()[0]
        return int(found)

    def latest_bar_ts(self, symbol: str, timeframe: Timeframe) -> datetime | None:
        row = self.conn.execute(
            "SELECT MAX(ts) FROM bars WHERE symbol = ? AND timeframe = ?",
            (symbol, str(timeframe)),
        ).fetchone()
        return from_db(row[0]) if row and row[0] else None

    def get_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        sql = "SELECT * FROM bars WHERE symbol = ? AND timeframe = ?"
        params: list[Any] = [symbol, str(timeframe)]
        if start:
            sql += " AND ts >= ?"
            params.append(to_db(start))
        if end:
            sql += " AND ts <= ?"
            params.append(to_db(end))
        sql += " ORDER BY ts"
        return [
            Bar(
                symbol=r["symbol"],
                timeframe=Timeframe(r["timeframe"]),
                ts=from_db(r["ts"]),
                open=r["open"],
                high=r["high"],
                low=r["low"],
                close=r["close"],
                volume=r["volume"],
                trade_count=r["trade_count"],
                vwap=r["vwap"],
            )
            for r in self.conn.execute(sql, params)
        ]

    # ------------------------------------------------------------------ news

    def upsert_news(self, items: Sequence[NewsItem]) -> UpsertResult:
        if not items:
            return UpsertResult(0, 0)
        # Gleiche ID kann bei Abfragen pro Ticker mehrfach auftauchen -> zuletzt gesehene gewinnt
        by_id = {item.id: item for item in items}
        fetched_at = to_db(utcnow())
        with self.conn:
            ids = list(by_id)
            existing: set[int] = set()
            for i in range(0, len(ids), _CHUNK):
                chunk = ids[i : i + _CHUNK]
                existing.update(
                    r[0]
                    for r in self.conn.execute(
                        f"SELECT id FROM news WHERE id IN ({','.join('?' * len(chunk))})", chunk
                    )
                )
            self.conn.executemany(
                _UPSERT_NEWS,
                [
                    {
                        "id": n.id,
                        "created_at": to_db(n.created_at),
                        "updated_at": to_db(n.updated_at) if n.updated_at else None,
                        "headline": n.headline,
                        "summary": n.summary,
                        "author": n.author,
                        "source": n.source,
                        "url": n.url,
                        "fetched_at": fetched_at,
                    }
                    for n in by_id.values()
                ],
            )
            self.conn.executemany(
                "INSERT INTO news_symbols (news_id, symbol) VALUES (?, ?) "
                "ON CONFLICT (news_id, symbol) DO NOTHING",
                [(n.id, s.upper()) for n in by_id.values() for s in n.symbols],
            )
        return UpsertResult(inserted=len(by_id) - len(existing), updated=len(existing))

    def latest_news_ts(self, symbol: str) -> datetime | None:
        row = self.conn.execute(
            "SELECT MAX(n.created_at) FROM news n "
            "JOIN news_symbols s ON s.news_id = n.id WHERE s.symbol = ?",
            (symbol.upper(),),
        ).fetchone()
        return from_db(row[0]) if row and row[0] else None

    # -------------------------------------------------------------- calendar

    def upsert_market_sessions(self, sessions: Sequence[TradingSession]) -> int:
        fetched_at = to_db(utcnow())
        with self.conn:
            self.conn.executemany(
                "INSERT INTO market_calendar (trade_date, open_utc, close_utc, fetched_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (trade_date) DO UPDATE SET "
                "open_utc = excluded.open_utc, close_utc = excluded.close_utc, "
                "fetched_at = excluded.fetched_at",
                [(s.day.isoformat(), to_db(s.open), to_db(s.close), fetched_at) for s in sessions],
            )
        return len(sessions)

    def calendar_range(self) -> tuple[date, date] | None:
        row = self.conn.execute(
            "SELECT MIN(trade_date), MAX(trade_date) FROM market_calendar"
        ).fetchone()
        if not row or row[0] is None:
            return None
        return date.fromisoformat(row[0]), date.fromisoformat(row[1])

    def market_session(self, day: date) -> TradingSession | None:
        row = self.conn.execute(
            "SELECT open_utc, close_utc FROM market_calendar WHERE trade_date = ?",
            (day.isoformat(),),
        ).fetchone()
        if row is None:
            return None
        return TradingSession(day, from_db(row[0]), from_db(row[1]))

    # ------------------------------------------------------------- fetch_log

    def log_start(self, entry: FetchLogEntry) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO fetch_log (job, kind, timeframe, mode, symbols, range_start, "
                "range_end, started_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entry.job,
                    entry.kind,
                    str(entry.timeframe) if entry.timeframe else None,
                    str(entry.mode),
                    ",".join(entry.symbols),
                    to_db(entry.range_start) if entry.range_start else None,
                    to_db(entry.range_end) if entry.range_end else None,
                    to_db(utcnow()),
                    str(FetchStatus.RUNNING),
                ),
            )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def log_finish(
        self, log_id: int, status: FetchStatus, rows: int | None = None, error: str | None = None
    ) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE fetch_log SET finished_at = ?, status = ?, rows = ?, error = ? "
                "WHERE id = ?",
                (to_db(utcnow()), str(status), rows, error, log_id),
            )

    def fetch_log_since(self, since: datetime) -> list[FetchLogRecord]:
        return [
            FetchLogRecord(
                id=r["id"],
                job=r["job"],
                kind=r["kind"],
                timeframe=Timeframe(r["timeframe"]) if r["timeframe"] else None,
                status=FetchStatus(r["status"]),
                symbols=r["symbols"],
                started_at=from_db(r["started_at"]),
                finished_at=from_db(r["finished_at"]) if r["finished_at"] else None,
                error=r["error"],
            )
            for r in self.conn.execute(
                "SELECT id, job, kind, timeframe, status, symbols, started_at, finished_at, error "
                "FROM fetch_log WHERE started_at >= ? ORDER BY id",
                (to_db(since),),
            )
        ]

    def last_finished(
        self, job: str, kind: str, timeframe: Timeframe | None, status: FetchStatus
    ) -> datetime | None:
        row = self.conn.execute(
            "SELECT MAX(finished_at) FROM fetch_log WHERE job = ? AND kind = ? "
            "AND timeframe IS ? AND status = ?",
            (job, kind, str(timeframe) if timeframe else None, str(status)),
        ).fetchone()
        return from_db(row[0]) if row and row[0] else None

    def last_ok_range_end(self, kind: str, symbols: Sequence[str]) -> datetime | None:
        row = self.conn.execute(
            "SELECT MAX(range_end) FROM fetch_log WHERE kind = ? AND symbols = ? AND status = ?",
            (kind, ",".join(symbols), str(FetchStatus.OK)),
        ).fetchone()
        return from_db(row[0]) if row and row[0] else None

    # ---------------------------------------------------------------- status

    def summary(self) -> dict[str, Any]:
        """Kompakte Übersicht für `bot status`."""
        c = self.conn
        return {
            "bars": [
                dict(r)
                for r in c.execute(
                    "SELECT timeframe, COUNT(DISTINCT symbol) AS symbols, COUNT(*) AS rows, "
                    "MIN(ts) AS first, MAX(ts) AS last FROM bars GROUP BY timeframe"
                )
            ],
            "news": dict(
                c.execute(
                    "SELECT COUNT(*) AS articles, MIN(created_at) AS first, "
                    "MAX(created_at) AS last FROM news"
                ).fetchone()
            ),
            "news_links": c.execute("SELECT COUNT(*) FROM news_symbols").fetchone()[0],
            "hourly_sessions": {
                str(r[0]): r[1]
                for r in c.execute(
                    "SELECT session, COUNT(*) FROM bars_with_session "
                    "WHERE timeframe = '1Hour' GROUP BY session ORDER BY session"
                )
            },
            "calendar": dict(
                c.execute(
                    "SELECT COUNT(*) AS trading_days, MIN(trade_date) AS first, "
                    "MAX(trade_date) AS last FROM market_calendar"
                ).fetchone()
            ),
            "last_fetches": [
                dict(r)
                for r in c.execute(
                    "SELECT id, job, kind, timeframe, mode, status, rows, started_at, "
                    "substr(symbols, 1, 40) AS symbols, error "
                    "FROM fetch_log ORDER BY id DESC LIMIT 10"
                )
            ],
        }
