"""Interface für Marktdatenquellen. Der DataService hängt nur hiervon ab (mockbar)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from bot.models import Bar, NewsItem, Timeframe


class MarketDataSource(Protocol):
    def get_bars(
        self, symbols: Sequence[str], timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]: ...

    def get_news(self, symbols: Sequence[str], start: datetime, end: datetime) -> list[NewsItem]:
        """News, die mindestens eines der Symbole betreffen."""
        ...
