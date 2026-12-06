"""Abstraktes Broker-Interface. Noch NICHT implementiert – nur der Vertrag für später.

Eine künftige `AlpacaPaperBroker`-Implementierung muss ihren Client über
`bot.broker.safety.create_trading_client` erzeugen (Paper-only-Sperre).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: Decimal
    avg_entry_price: Decimal
    market_value: Decimal
    unrealized_pl: Decimal


@dataclass(frozen=True)
class Account:
    account_id: str
    cash: Decimal
    equity: Decimal
    buying_power: Decimal
    is_paper: bool


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: OrderSide
    qty: Decimal
    type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None
    client_order_id: str | None = None


@dataclass(frozen=True)
class OrderResult:
    order_id: str
    client_order_id: str | None
    status: str
    symbol: str
    side: OrderSide
    qty: Decimal
    filled_qty: Decimal


class Broker(ABC):
    @abstractmethod
    def get_price(self, symbol: str) -> Decimal:
        """Aktueller Preis (letzter Trade bzw. Mid-Quote)."""

    @abstractmethod
    def get_positions(self) -> list[Position]:
        """Alle offenen Positionen."""

    @abstractmethod
    def place_order(self, order: OrderRequest) -> OrderResult:
        """Order platzieren. Muss vorher durch das risk-Modul freigegeben werden."""

    @abstractmethod
    def get_account(self) -> Account:
        """Kontostand und Kaufkraft."""
