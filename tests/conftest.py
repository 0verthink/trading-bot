from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bot.config import AppConfig
from bot.models import Bar, NewsItem, Timeframe
from bot.storage.sqlite import SQLiteStorage

NOW = datetime(2026, 12, 4, 21, 0, tzinfo=UTC)  # Freitag, nach Börsenschluss


def make_config(**overrides: object) -> AppConfig:
    raw: dict[str, object] = {
        "watchlist": [
            {"symbol": "AAPL"},
            {"symbol": "MSFT"},
            {"symbol": "SPY", "role": "benchmark"},
        ],
        "retry": {"attempts": 3, "base_delay_seconds": 0, "max_delay_seconds": 0},
    }
    raw.update(overrides)
    return AppConfig.model_validate(raw)


def make_bar(
    symbol: str,
    ts: datetime,
    close: float = 100.0,
    timeframe: Timeframe = Timeframe.DAY,
) -> Bar:
    return Bar(symbol, timeframe, ts, close - 1, close + 1, close - 2, close, 1000.0, 10, close)


def make_news(
    news_id: int, created_at: datetime, symbols: Sequence[str], headline: str = "h"
) -> NewsItem:
    return NewsItem(
        id=news_id,
        created_at=created_at,
        updated_at=created_at,
        headline=headline,
        summary="s",
        author="a",
        source="benzinga",
        url=f"https://example.com/{news_id}",
        symbols=tuple(symbols),
    )


class FakeSource:
    """Gemockte Alpaca-Quelle: liefert tägliche/stündliche Bars im angefragten Zeitraum."""

    def __init__(self, close: float = 100.0) -> None:
        self.close = close
        self.bar_calls: list[tuple[list[str], Timeframe, datetime, datetime]] = []
        self.news_calls: list[tuple[list[str], datetime, datetime]] = []
        self.news: list[NewsItem] = []
        self.fail_symbols: set[str] = set()

    def get_bars(
        self, symbols: Sequence[str], timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        self.bar_calls.append((list(symbols), timeframe, start, end))
        if self.fail_symbols & set(symbols):
            raise RuntimeError("API kaputt")
        step = timeframe.delta
        first = start.replace(minute=0, second=0, microsecond=0)
        if timeframe is Timeframe.DAY:
            first = first.replace(hour=5)
        bars = []
        for symbol in symbols:
            ts = first
            while ts <= end:
                if ts >= start:
                    bars.append(make_bar(symbol, ts, self.close, timeframe))
                ts += step
        return bars

    def get_news(self, symbols: Sequence[str], start: datetime, end: datetime) -> list[NewsItem]:
        self.news_calls.append((list(symbols), start, end))
        if self.fail_symbols & set(symbols):
            raise RuntimeError("News-API kaputt")
        return [
            n for n in self.news if set(symbols) & set(n.symbols) and start <= n.created_at <= end
        ]


@pytest.fixture(autouse=True)
def _reset_root_logger() -> Iterator[None]:
    """CLI-Tests rufen setup_logging auf; dessen Handler sollen nicht in andere Tests wirken."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def storage(tmp_path: Path) -> Iterator[SQLiteStorage]:
    s = SQLiteStorage.open(tmp_path / "test.db")
    yield s
    s.close()


@pytest.fixture
def config() -> AppConfig:
    return make_config()


@pytest.fixture
def now() -> datetime:
    return NOW


def days_ago(n: int) -> datetime:
    return NOW - timedelta(days=n)
