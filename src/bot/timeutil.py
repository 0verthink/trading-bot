"""Zeit-Helfer: intern wird ausschließlich mit timezone-aware UTC gearbeitet."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

# Festes Format, damit Zeitstempel in der DB lexikografisch sortierbar sind (MAX() funktioniert).
DB_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# Börsen-Zeitzone der US-Märkte (Handelstag, Kalender)
MARKET_TZ = ZoneInfo("America/New_York")


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    """Naive Zeitstempel gelten als UTC (so dokumentiert es auch alpaca-py)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def to_db(dt: datetime) -> str:
    return ensure_utc(dt).strftime(DB_FORMAT)


def from_db(value: str) -> datetime:
    return datetime.strptime(value, DB_FORMAT).replace(tzinfo=UTC)


def trade_date(ts: datetime, tz: ZoneInfo = MARKET_TZ) -> date:
    """Handelstag eines Zeitstempels in der Börsen-Zeitzone."""
    return ensure_utc(ts).astimezone(tz).date()
