"""Handelszeiten: Feiertage und verkürzte Tage aus dem Marktkalender.

Reihenfolge für `bot fetch` (Ist gerade Handelszeit?):
1. gespeicherter Kalender in der DB (Tabelle market_calendar, gepflegt von `bot daily`)
2. Alpaca-Kalender live, falls der Tag in der DB nicht abgedeckt ist
3. Mo–Fr 09:30–16:00 als letzte Rückfallebene
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from bot.broker.safety import EndpointNotAllowedError, create_trading_client
from bot.config import AppConfig, Secrets
from bot.models import TradingSession
from bot.retry import call_with_retry
from bot.storage.repository import CalendarRepository

log = logging.getLogger(__name__)


class MarketCalendar(Protocol):
    def session(self, day: date) -> TradingSession | None:
        """Handelssitzung an diesem Tag (Börsen-Zeitzone) oder None, wenn kein Handelstag."""
        ...


class SessionSource(Protocol):
    """Quelle für verbindliche Kalenderdaten (wird in der DB gespeichert, also kein Fallback)."""

    def sessions(self, start: date, end: date) -> list[TradingSession]: ...


class CalendarNotCoveredError(LookupError):
    pass


class StoredCalendar:
    """Liest den in der DB gespeicherten Kalender. Kein Eintrag innerhalb des gespeicherten
    Zeitraums = kein Handelstag (Wochenende/Feiertag). Außerhalb: CalendarNotCoveredError."""

    def __init__(self, repo: CalendarRepository) -> None:
        self._repo = repo
        self._range = repo.calendar_range()

    def session(self, day: date) -> TradingSession | None:
        if self._range is None or not (self._range[0] <= day <= self._range[1]):
            raise CalendarNotCoveredError(f"{day} nicht im gespeicherten Marktkalender")
        return self._repo.market_session(day)


class WeekdayCalendar:
    """Fallback ohne API: Mo–Fr 09:30–16:00, ohne Feiertage."""

    def __init__(self, tz: ZoneInfo) -> None:
        self.tz = tz

    def session(self, day: date) -> TradingSession | None:
        if day.weekday() >= 5:
            return None
        return TradingSession(
            day,
            datetime.combine(day, time(9, 30), self.tz),
            datetime.combine(day, time(16, 0), self.tz),
        )


class AlpacaMarketCalendar:
    """Nutzt GET /v2/calendar über den (Paper-)TradingClient. Ergebnisse werden pro Tag gecacht."""

    def __init__(self, config: AppConfig, secrets: Secrets) -> None:
        self._client = create_trading_client(config.alpaca, secrets)
        self._retry = config.retry
        self._tz = config.market.tz
        self._cache: dict[date, TradingSession | None] = {}

    def sessions(self, start: date, end: date) -> list[TradingSession]:
        from alpaca.trading.models import Calendar
        from alpaca.trading.requests import GetCalendarRequest

        days = call_with_retry(
            lambda: self._client.get_calendar(GetCalendarRequest(start=start, end=end)),
            self._retry,
            what="Marktkalender",
        )
        # Alpaca liefert open/close als naive Zeiten in New York
        result = [
            TradingSession(
                d.date, d.open.replace(tzinfo=self._tz), d.close.replace(tzinfo=self._tz)
            )
            for d in days
            if isinstance(d, Calendar) and start <= d.date <= end
        ]
        found = {s.day: s for s in result}
        day = start
        while day <= end:
            self._cache[day] = found.get(day)
            day += timedelta(days=1)
        return result

    def session(self, day: date) -> TradingSession | None:
        if day not in self._cache:
            self.sessions(day, day)
        return self._cache[day]


def is_market_open(
    calendar: MarketCalendar, now: datetime, tz: ZoneInfo, grace: timedelta = timedelta(0)
) -> bool:
    """True, wenn `now` innerhalb [open, close + grace] liegt."""
    local = now.astimezone(tz)
    session = calendar.session(local.date())
    if session is None:
        return False
    return session.open <= local <= session.close + grace


def build_alpaca_calendar(config: AppConfig, secrets: Secrets) -> AlpacaMarketCalendar | None:
    """Alpaca-Kalender oder None (abgeschaltet). Sicherheitsfehler werden nie verschluckt."""
    if not config.market.use_alpaca_calendar:
        return None
    try:
        return AlpacaMarketCalendar(config, secrets)
    except EndpointNotAllowedError:
        raise
    except Exception as exc:
        log.warning("Alpaca-Kalender nicht verfügbar (%s)", exc)
        return None


def market_clock(
    repo: CalendarRepository, live: MarketCalendar | None, tz: ZoneInfo
) -> MarketCalendar:
    """Kalender-Kette für die Marktzeit-Prüfung: DB -> Alpaca live -> Mo–Fr 09:30–16:00."""
    fallback: MarketCalendar = WeekdayCalendar(tz)
    if live is not None:
        fallback = _FallbackCalendar(live, fallback)
    return _FallbackCalendar(StoredCalendar(repo), fallback)


class _FallbackCalendar:
    def __init__(self, primary: MarketCalendar, fallback: MarketCalendar) -> None:
        self._primary = primary
        self._fallback = fallback

    def session(self, day: date) -> TradingSession | None:
        try:
            return self._primary.session(day)
        except EndpointNotAllowedError:
            raise  # Sicherheitsfehler nie verschlucken
        except CalendarNotCoveredError as exc:
            log.info("%s – frage nächste Quelle", exc)
            return self._fallback.session(day)
        except Exception as exc:
            log.warning("Marktkalender-Abfrage fehlgeschlagen (%s), nutze Rückfallebene", exc)
            return self._fallback.session(day)
