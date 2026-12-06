"""Alpaca-Implementierung von MarketDataSource (alpaca-py >= 0.45).

- Bars: StockHistoricalDataClient.get_stock_bars – das SDK paginiert automatisch.
- News: NewsClient.get_news – ebenfalls automatisch paginiert (50 pro Seite).
- Retries: alpaca-py wiederholt 429/504 selbst (3x, 3 s); darum liegt `call_with_retry`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical.news import NewsClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import NewsRequest, StockBarsRequest
from alpaca.data.timeframe import TimeFrame

from bot.config import AlpacaConfig, RetryConfig, Secrets
from bot.models import Bar, NewsItem, Timeframe
from bot.retry import call_with_retry
from bot.timeutil import ensure_utc

log = logging.getLogger(__name__)

_TIMEFRAMES: dict[Timeframe, TimeFrame] = {
    Timeframe.DAY: TimeFrame.Day,
    Timeframe.HOUR: TimeFrame.Hour,
}


class AlpacaDataSource:
    def __init__(self, cfg: AlpacaConfig, secrets: Secrets, retry: RetryConfig) -> None:
        self._feed = DataFeed(cfg.feed)
        self._adjustment = Adjustment(cfg.adjustment)
        self._retry = retry
        self._bars_client = StockHistoricalDataClient(secrets.api_key, secrets.secret_key)
        self._news_client = NewsClient(secrets.api_key, secrets.secret_key)

    def get_bars(
        self, symbols: Sequence[str], timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        request = StockBarsRequest(
            symbol_or_symbols=list(symbols),
            timeframe=_TIMEFRAMES[timeframe],
            start=ensure_utc(start),
            end=ensure_utc(end),
            feed=self._feed,
            adjustment=self._adjustment,
        )
        barset: Any = call_with_retry(
            lambda: self._bars_client.get_stock_bars(request),
            self._retry,
            what=f"Bars {timeframe} {','.join(symbols)}",
        )
        result: list[Bar] = []
        for symbol, bars in barset.data.items():
            for b in bars:
                result.append(
                    Bar(
                        symbol=symbol,
                        timeframe=timeframe,
                        ts=ensure_utc(b.timestamp),
                        open=float(b.open),
                        high=float(b.high),
                        low=float(b.low),
                        close=float(b.close),
                        volume=float(b.volume),
                        trade_count=int(b.trade_count) if b.trade_count is not None else None,
                        vwap=float(b.vwap) if b.vwap is not None else None,
                    )
                )
        return result

    def get_news(self, symbols: Sequence[str], start: datetime, end: datetime) -> list[NewsItem]:
        joined = ",".join(symbols)
        request = NewsRequest(
            symbols=joined,
            start=ensure_utc(start),
            end=ensure_utc(end),
            include_content=False,
        )
        newsset: Any = call_with_retry(
            lambda: self._news_client.get_news(request),
            self._retry,
            what=f"News {joined}",
        )
        return [
            NewsItem(
                id=int(n.id),
                created_at=ensure_utc(n.created_at),
                updated_at=ensure_utc(n.updated_at) if n.updated_at else None,
                headline=n.headline,
                summary=n.summary or None,
                author=n.author or None,
                source=n.source or None,
                url=n.url or None,
                symbols=tuple(s.upper() for s in (n.symbols or [])),
            )
            for n in newsset.data.get("news", [])
        ]
