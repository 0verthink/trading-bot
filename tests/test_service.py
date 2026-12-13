from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bot.config import AppConfig, ConfigError, load_config
from bot.data.service import NEWS_OVERLAP, DataService, year_chunks
from bot.models import Bar, FetchMode, Timeframe
from bot.storage.sqlite import SQLiteStorage
from tests.conftest import NOW, FakeSource, days_ago, make_bar, make_config, make_news

# Standard-Startdaten (config.DataConfig), 00:00 New York als UTC
DAY_START = datetime(2024, 12, 1, 5, tzinfo=UTC)  # EST
HOUR_START = datetime(2026, 11, 1, 4, tzinfo=UTC)  # 00:00 noch EDT (Umstellung erst um 02:00)
NEWS_START = HOUR_START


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
    assert day_call[2] == DAY_START
    assert hour_call[2] == HOUR_START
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
        (FetchMode.BACKFILL, HOUR_START, ["SPY"]),
    ]


def test_incremental_start_never_before_start_date(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    storage.upsert_bars(
        [make_bar("AAPL", days_ago(400), timeframe=Timeframe.HOUR)], feed="iex", adjustment="all"
    )
    plan = _service(config, storage, FakeSource()).plan_bar_requests(
        Timeframe.HOUR, FetchMode.INCREMENTAL, ["AAPL"]
    )
    assert plan[0][1] == HOUR_START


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
    assert day_call[2] == DAY_START  # ab start_date
    daily_rows = [r for r in _log_rows(storage) if r["job"] == "daily"]
    assert {(r["timeframe"], r["mode"]) for r in daily_rows} == {
        ("1Day", "full_refresh"),
        ("1Hour", "full_refresh"),
    }


def test_full_refresh_always_starts_at_start_date(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    """Kein rollierendes Fenster: Auch Jahre später wird die komplette Historie bereinigt."""
    source = FakeSource()
    later = NOW + timedelta(days=3 * 365)
    DataService(config, source, storage, job="daily", clock=lambda: later).daily(
        ["AAPL"], news=False
    )
    first = {tf: min(c[2] for c in source.bar_calls if c[1] is tf) for tf in Timeframe}
    assert first == {Timeframe.DAY: DAY_START, Timeframe.HOUR: HOUR_START}
    last = {tf: max(c[3] for c in source.bar_calls if c[1] is tf) for tf in Timeframe}
    assert last == {Timeframe.DAY: later, Timeframe.HOUR: later}


def test_hourly_full_refresh_overwrites_old_hourly_bars(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    old = datetime(2026, 11, 3, 15, tzinfo=UTC)
    storage.upsert_bars(
        [make_bar("AAPL", old, close=400.0, timeframe=Timeframe.HOUR)], feed="iex", adjustment="all"
    )
    _service(config, storage, FakeSource(close=100.0), job="daily").daily(["AAPL"], news=False)
    assert storage.get_bars("AAPL", Timeframe.HOUR, old, old)[0].close == 100.0


def test_daily_without_full_refresh_is_incremental(storage: SQLiteStorage) -> None:
    config = make_config(data={"daily": {"start_date": "2024-12-01", "full_refresh": False}})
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
    # je Batch drei Jahresblöcke (2024, 2025, 2026)
    assert [c[0] for c in source.bar_calls] == [["AAPL", "MSFT"]] * 3 + [["SPY"]] * 3


def test_error_is_logged_and_other_batches_continue(storage: SQLiteStorage) -> None:
    config = make_config(data={"bars_batch_size": 1})
    source = FakeSource()
    source.fail_symbols = {"MSFT"}
    service = _service(config, storage, source)
    service.update_bars(Timeframe.DAY, FetchMode.BACKFILL, ["AAPL", "MSFT", "SPY"])

    rows = _log_rows(storage)
    assert [r["status"] for r in rows] == ["ok"] * 3 + ["error"] * 3 + ["ok"] * 3
    assert "API kaputt" in str(rows[3]["error"])
    assert service.report.failed
    assert len(service.report.errors) == 3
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
    # MSFT wurde noch nie selbst abgefragt -> Backfill, obwohl schon eine MSFT-News da ist
    assert [r["mode"] for r in _log_rows(storage)] == ["backfill", "backfill"]

    source.news_calls.clear()
    service.update_news(["AAPL"], FetchMode.INCREMENTAL)
    [(_, start, _)] = source.news_calls
    assert start == NOW - NEWS_OVERLAP  # Ende des letzten erfolgreichen Abrufs
    assert storage.conn.execute("SELECT COUNT(*) FROM news").fetchone()[0] == 2


def test_news_first_run_starts_at_start_date(config: AppConfig, storage: SQLiteStorage) -> None:
    source = FakeSource()
    _service(config, storage, source).update_news(["SPY"], FetchMode.INCREMENTAL)
    [(_, start, _)] = source.news_calls
    assert start == NEWS_START
    assert _log_rows(storage)[0]["mode"] == "backfill"


def test_news_without_articles_continues_from_last_fetch(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    """SPY hat nie News: Der zweite Lauf darf nicht wieder ab start_date laden."""
    source = FakeSource()
    _service(config, storage, source).update_news(["SPY"], FetchMode.INCREMENTAL)
    later = NOW + timedelta(minutes=30)
    DataService(config, source, storage, job="t", clock=lambda: later).update_news(
        ["SPY"], FetchMode.INCREMENTAL
    )
    assert [c[1] for c in source.news_calls] == [NEWS_START, NOW - NEWS_OVERLAP]
    assert [r["mode"] for r in _log_rows(storage)] == ["backfill", "incremental"]


def test_failed_news_fetch_does_not_advance(config: AppConfig, storage: SQLiteStorage) -> None:
    source = FakeSource()
    source.fail_symbols = {"SPY"}
    _service(config, storage, source).update_news(["SPY"], FetchMode.INCREMENTAL)
    source.fail_symbols = set()
    _service(config, storage, source).update_news(["SPY"], FetchMode.INCREMENTAL)
    assert [c[1] for c in source.news_calls] == [NEWS_START, NEWS_START]


def test_news_backfill_mode_ignores_previous_fetches(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    source = FakeSource()
    service = _service(config, storage, source)
    service.update_news(["SPY"], FetchMode.INCREMENTAL)
    service.update_news(["SPY"], FetchMode.BACKFILL)
    assert [c[1] for c in source.news_calls] == [NEWS_START, NEWS_START]


# ------------------------------------------------------------------ start_date


def test_start_date_is_required_for_bars() -> None:
    with pytest.raises(ValueError, match="start_date"):
        make_config(data={"daily": {"full_refresh": True}})


def test_old_backfill_days_rejected_with_hint(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "data:\n  daily:\n    backfill_days: 730\n    full_refresh: true\n"
        "watchlist:\n  - symbol: AAPL\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=r"data\.daily\.backfill_days .*start_date"):
        load_config(cfg)


def test_repo_config_is_valid() -> None:
    """Die mitgelieferte config.yaml muss zum aktuellen Schema passen."""
    config = load_config(Path(__file__).parent.parent / "config.yaml")
    assert config.data.daily.full_refresh
    assert config.data.hourly.full_refresh


def test_end_delay_minutes(storage: SQLiteStorage) -> None:
    config = make_config(data={"end_delay_minutes": 16})
    source = FakeSource()
    _service(config, storage, source).update_bars(Timeframe.DAY, FetchMode.BACKFILL, ["AAPL"])
    end: datetime = source.bar_calls[-1][3]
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


# ------------------------------------------------------------------ Jahresblöcke


def test_year_chunks_split_at_new_year_utc() -> None:
    start = datetime(2024, 12, 1, 5, tzinfo=UTC)
    assert year_chunks(start, NOW) == [
        (start, datetime(2025, 1, 1, tzinfo=UTC)),
        (datetime(2025, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)),
        (datetime(2026, 1, 1, tzinfo=UTC), NOW),
    ]


def test_year_chunks_within_one_year() -> None:
    start = NOW - timedelta(hours=3)
    assert year_chunks(start, NOW) == [(start, NOW)]


def test_year_chunks_end_exactly_on_boundary() -> None:
    start = datetime(2025, 6, 1, tzinfo=UTC)
    boundary = datetime(2026, 1, 1, tzinfo=UTC)
    assert year_chunks(start, boundary) == [(start, boundary)]


class _FailingYearSource(FakeSource):
    """Schlägt nur für Anfragen fehl, die im Jahr 2025 beginnen."""

    def get_bars(
        self, symbols: Sequence[str], timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        if start.year == 2025:
            self.bar_calls.append((list(symbols), timeframe, start, end))
            raise RuntimeError("Timeout auf Seite 180")
        return super().get_bars(symbols, timeframe, start, end)


def test_failed_year_chunk_does_not_stop_other_chunks(
    config: AppConfig, storage: SQLiteStorage
) -> None:
    service = _service(config, storage, _FailingYearSource())
    service.update_bars(Timeframe.DAY, FetchMode.FULL_REFRESH, ["AAPL"])

    rows = _log_rows(storage)
    assert [(r["range_start"][:4], r["status"]) for r in rows] == [
        ("2024", "ok"),
        ("2025", "error"),
        ("2026", "ok"),
    ]
    assert service.report.errors == [
        "bars 1Day full_refresh 2025-01-01–2026-01-01 AAPL: RuntimeError: Timeout auf Seite 180"
    ]
    years = {r[0] for r in storage.conn.execute("SELECT DISTINCT substr(ts, 1, 4) FROM bars")}
    assert years == {"2024", "2026"}
