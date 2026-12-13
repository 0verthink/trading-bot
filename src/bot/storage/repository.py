"""Repository-Interfaces. Der Rest des Codes kennt nur diese Protokolle, nicht SQLite.

Für Postgres genügt später eine weitere Implementierung (z. B. storage/postgres.py) plus
eigene Migrationen unter storage/sql/postgres/.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from bot.models import (
    Bar,
    FetchLogEntry,
    FetchLogRecord,
    FetchStatus,
    NewsItem,
    Timeframe,
    TradingSession,
)


@dataclass(frozen=True)
class UpsertResult:
    inserted: int
    updated: int

    @property
    def total(self) -> int:
        return self.inserted + self.updated


class BarRepository(Protocol):
    def upsert_bars(self, bars: Sequence[Bar], *, feed: str, adjustment: str) -> UpsertResult: ...

    def latest_bar_ts(self, symbol: str, timeframe: Timeframe) -> datetime | None: ...

    def get_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]: ...


class NewsRepository(Protocol):
    def upsert_news(self, items: Sequence[NewsItem]) -> UpsertResult: ...

    def latest_news_ts(self, symbol: str) -> datetime | None: ...


class CalendarRepository(Protocol):
    def upsert_market_sessions(self, sessions: Sequence[TradingSession]) -> int: ...

    def calendar_range(self) -> tuple[date, date] | None:
        """Erster und letzter gespeicherter Handelstag (None, wenn leer)."""
        ...

    def market_session(self, day: date) -> TradingSession | None:
        """Gespeicherte Sitzung; None = kein Handelstag (nur innerhalb calendar_range gültig)."""
        ...


class FetchLogRepository(Protocol):
    def log_start(self, entry: FetchLogEntry) -> int: ...

    def log_finish(
        self, log_id: int, status: FetchStatus, rows: int | None = None, error: str | None = None
    ) -> None: ...

    def fetch_log_since(self, since: datetime) -> list[FetchLogRecord]:
        """Alle Einträge, die ab `since` gestartet wurden, älteste zuerst."""
        ...

    def last_finished(
        self, job: str, kind: str, timeframe: Timeframe | None, status: FetchStatus
    ) -> datetime | None:
        """Ende des jüngsten Eintrags mit diesem Job/Kind/Timeframe und Status."""
        ...

    def last_ok_range_end(self, kind: str, symbols: Sequence[str]) -> datetime | None:
        """Ende des abgefragten Zeitraums des jüngsten erfolgreichen Abrufs genau dieser
        Symbole (gleiche Reihenfolge wie beim Abruf)."""
        ...


class Storage(BarRepository, NewsRepository, CalendarRepository, FetchLogRepository, Protocol):
    """Bündelt alle Repositories einer Datenbank."""

    def close(self) -> None: ...
