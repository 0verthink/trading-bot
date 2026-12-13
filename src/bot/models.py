"""Eigene Domänenmodelle – bewusst unabhängig vom Alpaca-SDK."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum


class Timeframe(StrEnum):
    DAY = "1Day"
    HOUR = "1Hour"

    @property
    def delta(self) -> timedelta:
        return timedelta(days=1) if self is Timeframe.DAY else timedelta(hours=1)


class FetchMode(StrEnum):
    BACKFILL = "backfill"  # erster/expliziter Komplett-Load
    FULL_REFRESH = "full_refresh"  # komplettes Fenster neu laden und überschreiben
    INCREMENTAL = "incremental"  # nur ab der letzten gespeicherten Zeit


class FetchStatus(StrEnum):
    RUNNING = "running"
    OK = "ok"
    ERROR = "error"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str
    timeframe: Timeframe
    ts: datetime  # Beginn der Kerze, UTC
    open: float
    high: float
    low: float
    close: float
    volume: float
    trade_count: int | None = None
    vwap: float | None = None


@dataclass(frozen=True, slots=True)
class NewsItem:
    id: int
    created_at: datetime
    updated_at: datetime | None
    headline: str
    summary: str | None
    author: str | None
    source: str | None
    url: str | None
    symbols: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class TradingSession:
    """Reguläre Handelszeit eines Börsentags (open/close timezone-aware)."""

    day: date
    open: datetime
    close: datetime


@dataclass(frozen=True, slots=True)
class FetchLogRecord:
    """Gespeicherter fetch_log-Eintrag (gelesen, z. B. für `bot check`)."""

    id: int
    job: str
    kind: str
    timeframe: Timeframe | None
    status: FetchStatus
    symbols: str
    started_at: datetime
    finished_at: datetime | None
    error: str | None


@dataclass(slots=True)
class FetchLogEntry:
    job: str
    kind: str  # "bars" | "news" | "calendar"
    mode: FetchMode
    symbols: list[str]
    timeframe: Timeframe | None = None
    range_start: datetime | None = None
    range_end: datetime | None = None
