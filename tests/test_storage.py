from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta, timezone

import pytest

from bot.models import FetchLogEntry, FetchMode, FetchStatus, Timeframe
from bot.storage.migrations import discover, migrate
from bot.storage.sqlite import SQLiteStorage
from tests.conftest import days_ago, make_bar, make_news


def _count(storage: SQLiteStorage, table: str) -> int:
    return int(storage.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


# ------------------------------------------------------------------ migrations


def test_migrations_create_schema_and_are_idempotent(storage: SQLiteStorage) -> None:
    tables = {
        r[0] for r in storage.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"bars", "news", "news_symbols", "fetch_log", "schema_version"} <= tables
    assert migrate(storage.conn) == []  # zweiter Lauf: nichts zu tun
    versions = [r[0] for r in storage.conn.execute("SELECT version FROM schema_version")]
    assert versions == [m.version for m in discover()]


def test_migration_is_atomic_on_error() -> None:
    from bot.storage.migrations import Migration

    conn = sqlite3.connect(":memory:")
    broken = [Migration(1, "broken", "CREATE TABLE a (x INT); THIS IS NOT SQL;")]
    with pytest.raises(sqlite3.Error):
        migrate(conn, broken)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "a" not in tables
    assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0


# ------------------------------------------------------------------------ bars


def test_upsert_bars_inserts_and_does_not_duplicate(storage: SQLiteStorage) -> None:
    bars = [make_bar("AAPL", days_ago(i)) for i in range(5)]
    first = storage.upsert_bars(bars, feed="iex", adjustment="all")
    second = storage.upsert_bars(bars, feed="iex", adjustment="all")

    assert (first.inserted, first.updated) == (5, 0)
    assert (second.inserted, second.updated) == (0, 5)
    assert _count(storage, "bars") == 5


def test_upsert_bars_overwrites_values(storage: SQLiteStorage) -> None:
    """Full Refresh: bereinigte Kurse überschreiben die alten Werte."""
    ts = days_ago(10)
    storage.upsert_bars([make_bar("AAPL", ts, close=400.0)], feed="iex", adjustment="raw")
    storage.upsert_bars([make_bar("AAPL", ts, close=100.0)], feed="iex", adjustment="all")

    [bar] = storage.get_bars("AAPL", Timeframe.DAY)
    assert bar.close == 100.0
    row = storage.conn.execute("SELECT adjustment FROM bars").fetchone()
    assert row[0] == "all"


def test_bars_are_separated_by_timeframe_and_symbol(storage: SQLiteStorage) -> None:
    ts = days_ago(1)
    storage.upsert_bars(
        [
            make_bar("AAPL", ts),
            make_bar("AAPL", ts, timeframe=Timeframe.HOUR),
            make_bar("MSFT", ts),
        ],
        feed="iex",
        adjustment="all",
    )
    assert _count(storage, "bars") == 3


def test_duplicates_within_one_batch_count_once(storage: SQLiteStorage) -> None:
    ts = days_ago(1)
    result = storage.upsert_bars(
        [make_bar("AAPL", ts, 1.0), make_bar("AAPL", ts, 2.0)], feed="iex", adjustment="all"
    )
    assert result.inserted == 1
    assert storage.get_bars("AAPL", Timeframe.DAY)[0].close == 2.0


def test_timestamps_are_stored_in_utc(storage: SQLiteStorage) -> None:
    new_york_winter = timezone(timedelta(hours=-5))
    local = datetime(2026, 12, 4, 9, 30, tzinfo=new_york_winter)
    storage.upsert_bars(
        [make_bar("AAPL", local, timeframe=Timeframe.HOUR)], feed="iex", adjustment="all"
    )
    assert storage.conn.execute("SELECT ts FROM bars").fetchone()[0] == "2026-12-04T14:30:00Z"
    expected = datetime(2026, 12, 4, 14, 30, tzinfo=UTC)
    assert storage.latest_bar_ts("AAPL", Timeframe.HOUR) == expected


def test_latest_bar_ts(storage: SQLiteStorage) -> None:
    assert storage.latest_bar_ts("AAPL", Timeframe.DAY) is None
    storage.upsert_bars(
        [make_bar("AAPL", days_ago(i)) for i in (3, 1, 2)], feed="iex", adjustment="all"
    )
    assert storage.latest_bar_ts("AAPL", Timeframe.DAY) == days_ago(1)
    assert storage.latest_bar_ts("AAPL", Timeframe.HOUR) is None


# ------------------------------------------------------------------------ news


def test_upsert_news_dedupes_by_id_and_links_symbols(storage: SQLiteStorage) -> None:
    item = make_news(1, days_ago(1), ["AAPL", "MSFT"])
    first = storage.upsert_news([item, make_news(2, days_ago(2), ["AAPL"])])
    # Abruf für MSFT liefert dieselbe News nochmal
    second = storage.upsert_news([item])

    assert (first.inserted, first.updated) == (2, 0)
    assert (second.inserted, second.updated) == (0, 1)
    assert _count(storage, "news") == 2
    links = {tuple(r) for r in storage.conn.execute("SELECT news_id, symbol FROM news_symbols")}
    assert links == {(1, "AAPL"), (1, "MSFT"), (2, "AAPL")}


def test_upsert_news_updates_changed_article(storage: SQLiteStorage) -> None:
    storage.upsert_news([make_news(7, days_ago(1), ["AAPL"], headline="alt")])
    storage.upsert_news([make_news(7, days_ago(1), ["AAPL", "NVDA"], headline="neu")])

    assert storage.conn.execute("SELECT headline FROM news WHERE id=7").fetchone()[0] == "neu"
    assert _count(storage, "news_symbols") == 2


def test_latest_news_ts_per_symbol(storage: SQLiteStorage) -> None:
    storage.upsert_news([make_news(1, days_ago(3), ["AAPL"]), make_news(2, days_ago(1), ["MSFT"])])
    assert storage.latest_news_ts("AAPL") == days_ago(3)
    assert storage.latest_news_ts("MSFT") == days_ago(1)
    assert storage.latest_news_ts("NVDA") is None


# ------------------------------------------------------------------- fetch_log


def test_fetch_log_roundtrip(storage: SQLiteStorage) -> None:
    entry = FetchLogEntry(
        "daily",
        "bars",
        FetchMode.FULL_REFRESH,
        ["AAPL", "MSFT"],
        Timeframe.DAY,
        days_ago(730),
        days_ago(0),
    )
    log_id = storage.log_start(entry)
    row = storage.conn.execute("SELECT status FROM fetch_log WHERE id=?", (log_id,)).fetchone()
    assert row[0] == "running"

    storage.log_finish(log_id, FetchStatus.OK, rows=42)
    row = storage.conn.execute("SELECT * FROM fetch_log WHERE id=?", (log_id,)).fetchone()
    assert dict(row) | {"started_at": None, "finished_at": None} == {
        "id": log_id,
        "job": "daily",
        "kind": "bars",
        "timeframe": "1Day",
        "mode": "full_refresh",
        "symbols": "AAPL,MSFT",
        "range_start": "2024-12-04T21:00:00Z",
        "range_end": "2026-12-04T21:00:00Z",
        "started_at": None,
        "finished_at": None,
        "status": "ok",
        "rows": 42,
        "error": None,
    }
