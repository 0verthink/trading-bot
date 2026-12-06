from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from bot.data.market_calendar import (
    CalendarNotCoveredError,
    StoredCalendar,
    is_market_open,
    market_clock,
)
from bot.models import TradingSession
from bot.storage.sqlite import SQLiteStorage
from bot.timeutil import MARKET_TZ as NY

GRACE = timedelta(minutes=15)


def _session(day: date, close: time = time(16, 0)) -> TradingSession:
    return TradingSession(
        day, datetime.combine(day, time(9, 30), NY), datetime.combine(day, close, NY)
    )


class CountingCalendar:
    """Live-Kalender-Attrappe: zählt Aufrufe, Tag ist immer regulär offen."""

    def __init__(self) -> None:
        self.calls: list[date] = []

    def session(self, day: date) -> TradingSession | None:
        self.calls.append(day)
        return _session(day)


@pytest.fixture
def stored(storage: SQLiteStorage) -> SQLiteStorage:
    # 24.11.–28.11.2026: Thanksgiving (26.) geschlossen, 27. verkürzt bis 13:00
    storage.upsert_market_sessions(
        [
            _session(date(2026, 11, 24)),
            _session(date(2026, 11, 25)),
            _session(date(2026, 11, 27), close=time(13, 0)),
            _session(date(2026, 11, 30)),
        ]
    )
    return storage


def test_stored_calendar_holiday_inside_range_is_closed(stored: SQLiteStorage) -> None:
    cal = StoredCalendar(stored)
    assert cal.session(date(2026, 11, 26)) is None
    assert cal.session(date(2026, 11, 25)) == _session(date(2026, 11, 25))


def test_stored_calendar_outside_range_raises(stored: SQLiteStorage) -> None:
    with pytest.raises(CalendarNotCoveredError):
        StoredCalendar(stored).session(date(2026, 12, 1))


@pytest.mark.parametrize(
    ("now_et", "expected"),
    [
        (datetime(2026, 11, 25, 10, 0, tzinfo=NY), True),
        (datetime(2026, 11, 26, 11, 0, tzinfo=NY), False),  # Thanksgiving, aus der DB
        (datetime(2026, 11, 27, 13, 10, tzinfo=NY), True),  # verkürzt, in Kulanzzeit
        (datetime(2026, 11, 27, 14, 0, tzinfo=NY), False),  # nach verkürztem Schluss
    ],
)
def test_market_clock_uses_db_without_live_calls(
    stored: SQLiteStorage, now_et: datetime, expected: bool
) -> None:
    live = CountingCalendar()
    clock = market_clock(stored, live, NY)
    assert is_market_open(clock, now_et.astimezone(UTC), NY, GRACE) is expected
    assert live.calls == []  # DB deckt den Tag ab -> keine API-Abfrage


def test_market_clock_falls_back_to_live_outside_range(stored: SQLiteStorage) -> None:
    live = CountingCalendar()
    clock = market_clock(stored, live, NY)
    now = datetime(2026, 12, 2, 10, 0, tzinfo=NY)
    assert is_market_open(clock, now.astimezone(UTC), NY, GRACE) is True
    assert live.calls == [date(2026, 12, 2)]


def test_market_clock_weekday_fallback_without_anything(storage: SQLiteStorage) -> None:
    clock = market_clock(storage, None, NY)
    saturday = datetime(2026, 12, 5, 11, 0, tzinfo=NY)
    friday = datetime(2026, 12, 4, 11, 0, tzinfo=NY)
    assert is_market_open(clock, saturday.astimezone(UTC), NY, GRACE) is False
    assert is_market_open(clock, friday.astimezone(UTC), NY, GRACE) is True
