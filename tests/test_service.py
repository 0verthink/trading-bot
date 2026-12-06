from __future__ import annotations

from datetime import datetime, timedelta

from bot.config import AppConfig
from bot.data.service import NEWS_OVERLAP, DataService
from bot.models import FetchMode, Timeframe
from bot.storage.sqlite import SQLiteStorage
from tests.conftest import NOW, FakeSource, days_ago, make_bar, make_config, make_news


def _service(
    config: AppConfig, storage: SQLiteStorage, source: FakeSource, job: str = "t"
) -> DataService:
    return DataService(config, source, storage, job=job, clock=lambda: NOW)


def _log_rows(storage: SQLiteStorage) -> list[dict[str, object]]:
    return [dict(r) for r in storage.conn.execute("SELECT * FROM fetch_log ORDER BY id")]


def test_backfill_loads_full_windows(config: AppConfig, storage: SQLiteStorage) -> None:
    source = FakeSource()
    report = _service(config, storage, source).backfill(config.all_symbols, news=False)

    assert not report.failed
    day_call = next(c for c in source.bar_calls if c[1] is Timeframe.DAY)
    hour_call = next(c for c in source.bar_calls if c[1] is Timeframe.HOUR)
    assert day_call[0] == ["AAPL", "MSFT", "SPY"]  # gebündelt in einem Request
    assert day_call[2] == NOW - timedelta(days=730)
    assert hour_call[2] == NOW - timedelta(days=30)
    assert {r["mode"] for r in _log_rows(storage)} == {"backfill"}


def test_incremental_fetches_only_from_latest_bar(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    latest = NOW - timedelta(hours=5)
    storage.upsert_bars(
        [make_bar(s, latest, timeframe=Timeframe.HOUR) for s in ("AAPL", "MSFT")],
        feed="iex",
        adjustment="all",
    )
    source = FakeSource()
    _service(config, storage, source).update_bars(
        Timeframe.HOUR, FetchMode.INCREMENTAL, ["AAPL", "MSFT"]
    )

    [(symbols, _, start, end)] = source.bar_calls
    assert symbols == ["AAPL", "MSFT"]
    assert start == latest - timedelta(hours=1)  # eine Kerze Überlappung
    assert end == NOW


def test_incremental_backfills_symbols_without_data(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    storage.upsert_bars(
        [make_bar("AAPL", NOW - timedelta(hours=2), timeframe=Timeframe.HOUR)],
        feed="iex",
        adjustment="all",
    )
    service = _service(config, storage, FakeSource())
    plan = service.plan_bar_requests(Timeframe.HOUR, FetchMode.INCREMENTAL, ["AAPL", "SPY"])

    assert plan == [
        (FetchMode.INCREMENTAL, NOW - timedelta(hours=3), ["AAPL"]),
        (FetchMode.BACKFILL, NOW - timedelta(days=30), ["SPY"]),
    ]


def test_incremental_start_never_before_window(config: AppConfig, storage: SQLiteStorage) -> None:
    storage.upsert_bars(
        [make_bar("AAPL", days_ago(400), timeframe=Timeframe.HOUR)], feed="iex", adjustment="all"
    )
    plan = _service(config, storage, FakeSource()).plan_bar_requests(
        Timeframe.HOUR, FetchMode.INCREMENTAL, ["AAPL"]
    )
    assert plan[0][1] == NOW - timedelta(days=30)


def test_repeated_incremental_runs_do_not_duplicate(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    source = FakeSource()
    service = _service(config, storage, source)
    service.update_bars(Timeframe.HOUR, FetchMode.INCREMENTAL, ["AAPL"])
    count = storage.conn.execute("SELECT COUNT(*) FROM bars").fetchone()[0]
    service.update_bars(Timeframe.HOUR, FetchMode.INCREMENTAL, ["AAPL"])

    assert storage.conn.execute("SELECT COUNT(*) FROM bars").fetchone()[0] == count
    assert service.report.bars_updated == 2  # Überlappung: letzte Kerze + aktuelle


def test_daily_full_refresh_overwrites_history(config: AppConfig, storage: SQLiteStorage) -> None:
    """Split/Dividende: Alpaca bereinigt die Historie -> alter Kurs muss überschrieben werden."""
    _service(config, storage, FakeSource(close=400.0)).backfill(["AAPL"], news=False)
    old_ts = days_ago(700).replace(hour=5, minute=0)
    assert storage.get_bars("AAPL", Timeframe.DAY, old_ts, old_ts)[0].close == 400.0

    source = FakeSource(close=100.0)  # "nach dem Split"
    report = _service(config, storage, source, job="daily").daily(["AAPL"], news=False)

    assert storage.get_bars("AAPL", Timeframe.DAY, old_ts, old_ts)[0].close == 100.0
    assert report.bars_updated > 700
    day_call = next(c for c in source.bar_calls if c[1] is Timeframe.DAY)
    assert day_call[2] == NOW - timedelta(days=730)  # komplettes Fenster
    daily_rows = [r for r in _log_rows(storage) if r["job"] == "daily"]
    assert {(r["timeframe"], r["mode"]) for r in daily_rows} == {
        ("1Day", "full_refresh"),
        ("1Hour", "incremental"),
    }


def test_daily_without_full_refresh_is_incremental(storage: SQLiteStorage) -> None:
    config = make_config(data={"daily": {"backfill_days": 730, "full_refresh": False}})
    storage.upsert_bars([make_bar("AAPL", days_ago(1))], feed="iex", adjustment="all")
    source = FakeSource()
    _service(config, storage, source).daily(["AAPL"], news=False)
    day_call = next(c for c in source.bar_calls if c[1] is Timeframe.DAY)
    assert day_call[2] == days_ago(2)


def test_batches_respect_batch_size(storage: SQLiteStorage) -> None:
    config = make_config(data={"bars_batch_size": 2})
    source = FakeSource()
    _service(config, storage, source).update_bars(
        Timeframe.DAY, FetchMode.BACKFILL, ["AAPL", "MSFT", "SPY"]
    )
    assert [c[0] for c in source.bar_calls] == [["AAPL", "MSFT"], ["SPY"]]


def test_error_is_logged_and_other_batches_continue(storage: SQLiteStorage) -> None:
    config = make_config(data={"bars_batch_size": 1})
    source = FakeSource()
    source.fail_symbols = {"MSFT"}
    service = _service(config, storage, source)
    service.update_bars(Timeframe.DAY, FetchMode.BACKFILL, ["AAPL", "MSFT", "SPY"])

    rows = _log_rows(storage)
    assert [r["status"] for r in rows] == ["ok", "error", "ok"]
    assert "API kaputt" in str(rows[1]["error"])
    assert service.report.failed
    assert len(service.report.errors) == 1
    symbols = {r[0] for r in storage.conn.execute("SELECT DISTINCT symbol FROM bars")}
    assert symbols == {"AAPL", "SPY"}


def test_news_incremental_with_overlap_and_dedupe(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    source = FakeSource()
    shared = make_news(1, days_ago(2), ["AAPL", "MSFT"])
    source.news = [shared, make_news(2, days_ago(1), ["AAPL"])]
    service = _service(config, storage, source)

    service.update_news(["AAPL", "MSFT"], FetchMode.INCREMENTAL)
    assert storage.conn.execute("SELECT COUNT(*) FROM news").fetchone()[0] == 2
    assert service.report.news_inserted == 2  # die geteilte News nur einmal neu

    source.news_calls.clear()
    service.update_news(["AAPL"], FetchMode.INCREMENTAL)
    [(_, start, _)] = source.news_calls
    assert start == days_ago(1) - NEWS_OVERLAP
    assert storage.conn.execute("SELECT COUNT(*) FROM news").fetchone()[0] == 2


def test_news_first_run_uses_backfill_window(config: AppConfig, storage: SQLiteStorage) -> None:
    source = FakeSource()
    _service(config, storage, source).update_news(["SPY"], FetchMode.INCREMENTAL)
    [(_, start, _)] = source.news_calls
    assert start == NOW - timedelta(days=30)
    assert _log_rows(storage)[0]["mode"] == "backfill"


def test_end_delay_minutes(storage: SQLiteStorage) -> None:
    config = make_config(data={"end_delay_minutes": 16})
    source = FakeSource()
    _service(config, storage, source).update_bars(Timeframe.DAY, FetchMode.BACKFILL, ["AAPL"])
    end: datetime = source.bar_calls[0][3]
    assert end == NOW - timedelta(minutes=16)


def test_log_skipped(config: AppConfig, storage: SQLiteStorage) -> None:
    _service(config, storage, FakeSource(), job="fetch").log_skipped(["AAPL"], "Markt geschlossen")
    [row] = _log_rows(storage)
    assert (row["status"], row["error"], row["rows"]) == ("skipped", "Markt geschlossen", 0)


# ------------------------------------------------------------------ news aliases


def _alias_config() -> AppConfig:
    return make_config(
        watchlist=[{"symbol": "GOOGL", "news_aliases": ["goog"]}, {"symbol": "AAPL"}]
    )


def test_news_alias_is_queried_and_mapped_to_watchlist_symbol(storage: SQLiteStorage) -> None:
    config = _alias_config()
    source = FakeSource()
    source.news = [
        make_news(1, days_ago(2), ["GOOG"]),
        make_news(2, days_ago(1), ["GOOG", "GOOGL"]),  # beide Ticker -> nur ein Link
        make_news(3, days_ago(1), ["AAPL", "GOOG"]),
    ]
    service = _service(config, storage, source)
    service.update_news(["GOOGL"], FetchMode.INCREMENTAL)

    assert source.news_calls[0][0] == ["GOOGL", "GOOG"]
    links = {tuple(r) for r in storage.conn.execute("SELECT news_id, symbol FROM news_symbols")}
    assert links == {(1, "GOOGL"), (2, "GOOGL"), (3, "AAPL"), (3, "GOOGL")}
    assert storage.latest_news_ts("GOOGL") == days_ago(1)  # inkrementell funktioniert
    log_symbols = storage.conn.execute("SELECT symbols FROM fetch_log").fetchone()[0]
    assert log_symbols == "GOOGL,GOOG"


def test_news_alias_mapping_applies_to_other_queries(storage: SQLiteStorage) -> None:
    source = FakeSource()
    source.news = [make_news(5, days_ago(1), ["AAPL", "GOOG"])]
    _service(_alias_config(), storage, source).update_news(["AAPL"], FetchMode.INCREMENTAL)
    links = {tuple(r) for r in storage.conn.execute("SELECT news_id, symbol FROM news_symbols")}
    assert links == {(5, "AAPL"), (5, "GOOGL")}


def test_news_alias_validation() -> None:
    import pytest

    with pytest.raises(ValueError, match="selbst in der Watchlist"):
        make_config(watchlist=[{"symbol": "GOOGL", "news_aliases": ["AAPL"]}, {"symbol": "AAPL"}])
    with pytest.raises(ValueError, match="mehrfach"):
        make_config(
            watchlist=[
                {"symbol": "GOOGL", "news_aliases": ["GOOG"]},
                {"symbol": "XYZ", "news_aliases": ["GOOG"]},
            ]
        )
