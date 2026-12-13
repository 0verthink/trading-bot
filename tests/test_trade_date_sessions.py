from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest

from bot.data.service import DataService
from bot.models import Timeframe, TradingSession
from bot.storage.migrations import discover, migrate
from bot.storage.sqlite import SQLiteStorage
from bot.timeutil import MARKET_TZ
from tests.conftest import NOW, FakeSource, make_bar, make_config

NY = MARKET_TZ


def _session(day: date, close: time = time(16, 0)) -> TradingSession:
    return TradingSession(
        day, datetime.combine(day, time(9, 30), NY), datetime.combine(day, close, NY)
    )


class FakeCalendar:
    def __init__(self, sessions: list[TradingSession], fail: bool = False) -> None:
        self._sessions = sessions
        self.fail = fail
        self.calls: list[tuple[date, date]] = []

    def sessions(self, start: date, end: date) -> list[TradingSession]:
        self.calls.append((start, end))
        if self.fail:
            raise RuntimeError("Kalender down")
        return [s for s in self._sessions if start <= s.day <= end]


# ------------------------------------------------------------------ trade_date


@pytest.mark.parametrize(
    ("ts", "timeframe", "expected"),
    [
        (datetime(2026, 12, 4, 5, 0, tzinfo=UTC), Timeframe.DAY, "2026-12-04"),  # Winter, UTC-5
        (datetime(2026, 7, 1, 4, 0, tzinfo=UTC), Timeframe.DAY, "2026-07-01"),  # Sommer, UTC-4
        # 19:00 ET nachbörslich = 00:00Z am Folgetag -> Handelstag bleibt der Vortag
        (datetime(2026, 12, 5, 0, 0, tzinfo=UTC), Timeframe.HOUR, "2026-12-04"),
        (datetime(2026, 12, 4, 14, 0, tzinfo=UTC), Timeframe.HOUR, "2026-12-04"),
    ],
)
def test_trade_date_is_new_york_date(
    storage: SQLiteStorage, ts: datetime, timeframe: Timeframe, expected: str
) -> None:
    storage.upsert_bars([make_bar("AAPL", ts, timeframe=timeframe)], feed="iex", adjustment="all")
    assert storage.conn.execute("SELECT trade_date FROM bars").fetchone()[0] == expected


def test_migration_002_backfills_existing_rows(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "old.db")
    all_migrations = discover()
    migrate(conn, [m for m in all_migrations if m.version == 1])
    conn.executemany(
        "INSERT INTO bars VALUES (?, ?, ?, 1, 1, 1, 1, 1, NULL, NULL, 'iex', 'all', ?)",
        [
            ("AAPL", "1Day", "2026-07-01T04:00:00Z", "2026-07-01T04:00:00Z"),
            ("AAPL", "1Hour", "2026-12-05T00:00:00Z", "2026-12-05T00:00:00Z"),
        ],
    )
    conn.commit()

    assert migrate(conn, all_migrations) == [m.version for m in all_migrations if m.version > 1]
    rows = conn.execute("SELECT timeframe, trade_date FROM bars ORDER BY timeframe").fetchall()
    assert rows == [("1Day", "2026-07-01"), ("1Hour", "2026-12-04")]


def test_python_migration_is_atomic(tmp_path: Path) -> None:
    from bot.storage.migrations import Migration

    def broken(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE half_done (x INT)")
        raise RuntimeError("boom")

    conn = sqlite3.connect(tmp_path / "x.db")
    with pytest.raises(RuntimeError):
        migrate(conn, [Migration(1, "broken", upgrade=broken)])
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "half_done" not in tables


# --------------------------------------------------------------------- session


def _sessions_by_hour(storage: SQLiteStorage, day: str) -> dict[str, str | None]:
    return {
        r[0][11:16]: r[1]
        for r in storage.conn.execute(
            "SELECT ts, session FROM bars_with_session "
            "WHERE timeframe = '1Hour' AND trade_date = ? ORDER BY ts",
            (day,),
        )
    }


def _hourly_bars(day: date, hours_et: range) -> list:  # type: ignore[type-arg]
    return [
        make_bar("AAPL", datetime.combine(day, time(h), NY), timeframe=Timeframe.HOUR)
        for h in hours_et
    ]


def test_session_classification_regular_day(storage: SQLiteStorage) -> None:
    day = date(2026, 12, 4)
    storage.upsert_market_sessions([_session(day)])
    storage.upsert_bars(_hourly_bars(day, range(7, 20)), feed="iex", adjustment="all")

    by_hour = _sessions_by_hour(storage, "2026-12-04")
    # Schlüssel sind UTC-Stunden (Winter: ET + 5)
    assert by_hour == {
        "12:00": "pre",  # 07:00 ET
        "13:00": "pre",  # 08:00 ET
        "14:00": "mixed",  # 09:00 ET: 09:00–10:00 überlappt die Eröffnung 09:30
        "15:00": "regular",
        "16:00": "regular",
        "17:00": "regular",
        "18:00": "regular",
        "19:00": "regular",
        "20:00": "regular",  # 15:00 ET: endet genau um 16:00
        "21:00": "post",  # 16:00 ET
        "22:00": "post",
        "23:00": "post",
        "00:00": "post",  # 19:00 ET, UTC schon Folgetag, Handelstag aber 04.12.
    }


def test_session_classification_early_close(storage: SQLiteStorage) -> None:
    day = date(2026, 11, 27)  # Tag nach Thanksgiving, Schluss 13:00 ET
    storage.upsert_market_sessions([_session(day, close=time(13, 0))])
    storage.upsert_bars(_hourly_bars(day, range(12, 15)), feed="iex", adjustment="all")

    assert list(_sessions_by_hour(storage, "2026-11-27").values()) == ["regular", "post", "post"]


def test_session_unknown_without_calendar_and_null_for_daily(storage: SQLiteStorage) -> None:
    day = date(2026, 12, 3)
    storage.upsert_bars(_hourly_bars(day, range(11, 12)), feed="iex", adjustment="all")
    storage.upsert_bars(
        [make_bar("AAPL", datetime(2026, 12, 3, 5, tzinfo=UTC))], feed="iex", adjustment="all"
    )
    rows = dict(storage.conn.execute("SELECT timeframe, session FROM bars_with_session").fetchall())
    assert rows == {"1Hour": "unknown", "1Day": None}


def test_is_regular_hours_flag(storage: SQLiteStorage) -> None:
    day = date(2026, 12, 4)
    storage.upsert_market_sessions([_session(day)])
    storage.upsert_bars(_hourly_bars(day, range(9, 11)), feed="iex", adjustment="all")
    flags = [
        r[0]
        for r in storage.conn.execute("SELECT is_regular_hours FROM bars_with_session ORDER BY ts")
    ]
    assert flags == [0, 1]  # 09:00 (mixed) zählt nicht als regulär


# ------------------------------------------------------------- calendar sync


def test_service_syncs_calendar_from_earliest_start_plus_year(storage: SQLiteStorage) -> None:
    calendar = FakeCalendar([_session(date(2026, 12, 3)), _session(date(2026, 12, 4))])
    service = DataService(
        make_config(), FakeSource(), storage, job="daily", calendar=calendar, clock=lambda: NOW
    )
    service.daily(["AAPL"], news=False)

    # ab dem frühesten start_date (Tageskerzen, Standard 2024-12-01) bis 365 Tage voraus
    assert calendar.calls == [(date(2024, 12, 1), date(2027, 12, 4))]
    assert storage.conn.execute("SELECT COUNT(*) FROM market_calendar").fetchone()[0] == 2
    row = storage.conn.execute(
        "SELECT kind, mode, status, rows FROM fetch_log WHERE kind = 'calendar'"
    ).fetchone()
    assert tuple(row) == ("calendar", "full_refresh", "ok", 2)


def test_calendar_failure_is_logged_but_bars_still_load(storage: SQLiteStorage) -> None:
    service = DataService(
        make_config(),
        FakeSource(),
        storage,
        job="daily",
        calendar=FakeCalendar([], fail=True),
        clock=lambda: NOW,
    )
    report = service.daily(["AAPL"], news=False)

    assert report.failed
    statuses = {tuple(r) for r in storage.conn.execute("SELECT kind, status FROM fetch_log")}
    assert statuses == {("calendar", "error"), ("bars", "ok")}
    assert storage.conn.execute("SELECT COUNT(*) FROM bars").fetchone()[0] > 0


def test_intraday_does_not_sync_calendar(storage: SQLiteStorage) -> None:
    calendar = FakeCalendar([_session(date(2026, 12, 4))])
    DataService(
        make_config(), FakeSource(), storage, job="fetch", calendar=calendar, clock=lambda: NOW
    ).intraday(["AAPL"], news=False)
    assert calendar.calls == []
