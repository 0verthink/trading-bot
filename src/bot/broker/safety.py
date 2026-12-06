"""Sicherheitsregel: Es darf nur gegen den Paper-Endpoint gehandelt werden.

Jeder Zugriff auf die Alpaca-Trading-API (auch der Marktkalender) muss über
`create_trading_client` bzw. `assert_endpoint_allowed` laufen. Der Live-Endpoint wirft
`LiveTradingNotAllowedError`, solange `alpaca.allow_live` in der Config nicht `true` ist.
Unbekannte Endpoints werden immer abgelehnt.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from alpaca.common.enums import BaseURL

from bot.config import AlpacaConfig, Secrets

if TYPE_CHECKING:
    from alpaca.trading.client import TradingClient

log = logging.getLogger(__name__)

PAPER_URL: str = BaseURL.TRADING_PAPER.value  # https://paper-api.alpaca.markets
LIVE_URL: str = BaseURL.TRADING_LIVE.value  # https://api.alpaca.markets


class EndpointNotAllowedError(RuntimeError):
    pass


class LiveTradingNotAllowedError(EndpointNotAllowedError):
    pass


def _normalize(url: str) -> str:
    return url.strip().rstrip("/").lower()


def assert_endpoint_allowed(url: str, *, allow_live: bool) -> bool:
    """Prüft den Endpoint. Gibt True für Paper, False für (erlaubtes) Live zurück."""
    normalized = _normalize(url)
    if normalized == PAPER_URL:
        return True
    if normalized == LIVE_URL:
        if not allow_live:
            raise LiveTradingNotAllowedError(
                f"Live-Endpoint {LIVE_URL} ist gesperrt. Nur Paper Trading erlaubt "
                "(alpaca.allow_live ist nicht gesetzt)."
            )
        log.warning("ACHTUNG: Live-Endpoint aktiv (alpaca.allow_live = true)")
        return False
    raise EndpointNotAllowedError(
        f"Unbekannter Trading-Endpoint {url!r}. Erlaubt: {PAPER_URL} (und {LIVE_URL} nur mit "
        "alpaca.allow_live)."
    )


def create_trading_client(cfg: AlpacaConfig, secrets: Secrets) -> TradingClient:
    """Einziger erlaubter Weg, einen TradingClient zu erzeugen."""
    from alpaca.trading.client import TradingClient

    is_paper = assert_endpoint_allowed(cfg.trading_base_url, allow_live=cfg.allow_live)
    client = TradingClient(
        api_key=secrets.api_key,
        secret_key=secrets.secret_key,
        paper=is_paper,
        url_override=_normalize(cfg.trading_base_url),
    )
    # Doppelte Absicherung: tatsächlich verwendete Basis-URL nochmals prüfen.
    assert_endpoint_allowed(str(client._base_url), allow_live=cfg.allow_live)
    return client
