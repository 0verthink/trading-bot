"""Retries mit exponentiellem Backoff und Jitter.

alpaca-py wiederholt selbst nur HTTP 429/504, maximal 3x mit festen 3 s Pause. Diese Schicht
liegt außen herum und fängt zusätzlich 5xx, Netzwerkfehler und länger anhaltende Rate Limits ab.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable

import requests
from alpaca.common.exceptions import APIError, RetryException

from bot.config import RetryConfig

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


def is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, RetryException):
        return True
    if isinstance(exc, APIError):
        try:
            status = exc.status_code
        except Exception:  # http_error fehlt -> Status unbekannt
            return False
        return status in RETRYABLE_STATUS
    return isinstance(exc, requests.ConnectionError | requests.Timeout)


def call_with_retry[T](
    fn: Callable[[], T],
    cfg: RetryConfig,
    *,
    what: str = "API-Aufruf",
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    for attempt in range(1, cfg.attempts + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt >= cfg.attempts or not is_retryable(exc):
                raise
            delay = min(cfg.max_delay_seconds, cfg.base_delay_seconds * 2 ** (attempt - 1))
            delay *= random.uniform(0.8, 1.2)  # Jitter
            log.warning(
                "%s fehlgeschlagen (Versuch %d/%d): %s – neuer Versuch in %.1fs",
                what,
                attempt,
                cfg.attempts,
                exc,
                delay,
            )
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover
