"""`bot check`: Prüft, ob die Datengrundlage vollständig und aktuell ist.

Liest nur die Datenbank und das Sicherungsverzeichnis (keine API, keine Keys nötig).
Jede Prüfung liefert OK, FEHLER oder ÜBERSPRUNGEN. Bei mindestens einem FEHLER endet
`bot check` mit Exit 1; im Container löst das per OnFailure= die ntfy-Meldung aus.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from functools import cached_property
from pathlib import Path

from bot.config import AppConfig
from bot.data.market_calendar import CalendarNotCoveredError, StoredCalendar
from bot.models import FetchStatus, Timeframe
from bot.storage.repository import Storage
from bot.timeutil import trade_date

# bot-daily.timer läuft um 17:00 New York. Ab dieser Uhrzeit muss die Tageskerze des
# heutigen Handelstags in der DB sein (Puffer für Laufzeit und Retries).
DAILY_READY_AT = time(17, 30)
# Stundenkerzen von heute erst prüfen, wenn seit der Eröffnung mehrere fetch-Läufe waren.
HOURLY_GRACE = timedelta(hours=2)
FETCH_LOG_WINDOW = timedelta(hours=24)
STUCK_AFTER = timedelta(hours=1)
BACKUP_MAX_AGE = timedelta(hours=26)  # täglich 18:00 New York + Puffer
CALENDAR_MIN_AHEAD = timedelta(days=30)
MAX_LOOKBACK_DAYS = 14  # so weit wird höchstens nach dem letzten Handelstag gesucht
MAX_LISTED = 5  # so viele Einzelfälle pro Prüfung in der Ausgabe

BACKUP_NAME = re.compile(r"-(\d{8}T\d{6}Z)\.db$")


class CheckStatus(StrEnum):
    OK = "OK"
    FAILED = "FEHLER"
    SKIPPED = "ÜBERSPRUNGEN"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: CheckStatus
    detail: str


def run_checks(
    config: AppConfig, storage: Storage, now: datetime, backup_dir: Path
) -> list[CheckResult]:
    """Alle Prüfungen. Eine Prüfung, die selbst abstürzt, zählt als FEHLER."""
    ctx = _Context(config, storage, now.astimezone(UTC))
    checks: list[tuple[str, Callable[[], CheckResult]]] = [
        ("fetch_log", lambda: _check_fetch_log(ctx)),
        ("tageskerzen", lambda: _check_daily_bars(ctx)),
        ("stundenkerzen", lambda: _check_hourly_bars(ctx)),
        ("daily-lauf", lambda: _check_daily_run(ctx)),
        ("sicherung", lambda: _check_backup(ctx, backup_dir)),
        ("kalender", lambda: _check_calendar(ctx)),
    ]
    results = []
    for name, check in checks:
        try:
            results.append(check())
        except CalendarNotCoveredError as exc:
            results.append(CheckResult(name, CheckStatus.FAILED, str(exc)))
        except Exception as exc:
            results.append(CheckResult(name, CheckStatus.FAILED, f"Prüfung abgebrochen: {exc!r}"))
    return results


@dataclass
class _Context:
    config: AppConfig
    storage: Storage
    now: datetime  # UTC

    @cached_property
    def calendar(self) -> StoredCalendar:
        # Erst bei Bedarf lesen: Ein DB-Fehler hier soll nur die betroffene Prüfung treffen.
        return StoredCalendar(self.storage)

    @property
    def local_now(self) -> datetime:
        return self.now.astimezone(self.config.market.tz)


def last_completed_trading_day(calendar: StoredCalendar, local_now: datetime) -> date:
    """Letzter Handelstag, dessen Tageskerze schon geladen sein muss."""
    day = local_now.date()
    if calendar.session(day) is not None and local_now.time() >= DAILY_READY_AT:
        return day
    for _ in range(MAX_LOOKBACK_DAYS):
        day -= timedelta(days=1)
        if calendar.session(day) is not None:
            return day
    raise CalendarNotCoveredError(
        f"kein Handelstag in den {MAX_LOOKBACK_DAYS} Tagen vor {local_now.date()} im Kalender"
    )


def _listing(items: Sequence[str]) -> str:
    shown = ", ".join(items[:MAX_LISTED])
    return shown + (f" (+{len(items) - MAX_LISTED} weitere)" if len(items) > MAX_LISTED else "")


def _check_fetch_log(ctx: _Context) -> CheckResult:
    records = ctx.storage.fetch_log_since(ctx.now - FETCH_LOG_WINDOW)
    errors = [r for r in records if r.status is FetchStatus.ERROR]
    stuck = [
        r
        for r in records
        if r.status is FetchStatus.RUNNING and r.started_at < ctx.now - STUCK_AFTER
    ]
    if not errors and not stuck:
        return CheckResult(
            "fetch_log", CheckStatus.OK, f"{len(records)} Einträge in 24 h ohne Fehler"
        )
    parts = []
    if errors:
        described = [
            f"#{r.id} {r.job}/{r.kind}{'/' + r.timeframe if r.timeframe else ''} "
            f"[{r.symbols[:30]}]: {(r.error or '?')[:80]}"
            for r in errors
        ]
        parts.append(f"{len(errors)} Fehler in 24 h: {_listing(described)}")
    if stuck:
        parts.append(
            f"{len(stuck)} hängende Läufe (running > 1 h): "
            + _listing([f"#{r.id} {r.job}/{r.kind}" for r in stuck])
        )
    return CheckResult("fetch_log", CheckStatus.FAILED, "; ".join(parts))


def _check_daily_bars(ctx: _Context) -> CheckResult:
    expected = last_completed_trading_day(ctx.calendar, ctx.local_now)
    tz = ctx.config.market.tz
    stale = []
    for symbol in ctx.config.all_symbols:
        ts = ctx.storage.latest_bar_ts(symbol, Timeframe.DAY)
        if ts is None:
            stale.append(f"{symbol} (keine)")
        elif trade_date(ts, tz) < expected:
            stale.append(f"{symbol} ({trade_date(ts, tz)})")
    if stale:
        return CheckResult(
            "tageskerzen",
            CheckStatus.FAILED,
            f"erwartet bis {expected}, veraltet: {_listing(stale)}",
        )
    n = len(ctx.config.all_symbols)
    return CheckResult("tageskerzen", CheckStatus.OK, f"alle {n} Symbole bis {expected}")


def _check_hourly_bars(ctx: _Context) -> CheckResult:
    today = ctx.local_now.date()
    session = ctx.calendar.session(today)
    if session is None:
        return CheckResult("stundenkerzen", CheckStatus.SKIPPED, f"{today} kein Handelstag")
    if ctx.now < session.open + HOURLY_GRACE:
        return CheckResult("stundenkerzen", CheckStatus.SKIPPED, "zu früh nach der Eröffnung")
    missing = []
    for symbol in ctx.config.all_symbols:
        ts = ctx.storage.latest_bar_ts(symbol, Timeframe.HOUR)
        if ts is None or ts < session.open:
            missing.append(symbol)
    if missing:
        return CheckResult(
            "stundenkerzen",
            CheckStatus.FAILED,
            f"keine Kerze seit Eröffnung {today}: {_listing(missing)}",
        )
    n = len(ctx.config.all_symbols)
    return CheckResult("stundenkerzen", CheckStatus.OK, f"alle {n} Symbole mit Kerzen von {today}")


def _check_daily_run(ctx: _Context) -> CheckResult:
    expected = last_completed_trading_day(ctx.calendar, ctx.local_now)
    session = ctx.calendar.session(expected)
    assert session is not None  # last_completed_trading_day liefert nur Handelstage
    last = ctx.storage.last_finished("daily", "bars", Timeframe.DAY, FetchStatus.OK)
    if last is None:
        return CheckResult("daily-lauf", CheckStatus.FAILED, "noch nie erfolgreich gelaufen")
    when = f"{last.astimezone(ctx.config.market.tz):%Y-%m-%d %H:%M} New York"
    if last < session.close:
        return CheckResult(
            "daily-lauf",
            CheckStatus.FAILED,
            f"letzter erfolgreicher Lauf {when}, erwartet nach Schluss am {expected}",
        )
    return CheckResult("daily-lauf", CheckStatus.OK, f"zuletzt {when}")


def _check_backup(ctx: _Context, backup_dir: Path) -> CheckResult:
    stamps = []
    for path in backup_dir.glob("*.db"):
        match = BACKUP_NAME.search(path.name)
        if match:
            stamps.append(datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC))
    if not stamps:
        return CheckResult("sicherung", CheckStatus.FAILED, f"keine Sicherung in {backup_dir}")
    newest = max(stamps)
    age = ctx.now - newest
    hours = age.total_seconds() / 3600
    if age > BACKUP_MAX_AGE:
        return CheckResult(
            "sicherung", CheckStatus.FAILED, f"neueste Sicherung ist {hours:.0f} h alt"
        )
    return CheckResult("sicherung", CheckStatus.OK, f"neueste vor {hours:.1f} h")


def _check_calendar(ctx: _Context) -> CheckResult:
    covered = ctx.storage.calendar_range()
    needed = (ctx.local_now + CALENDAR_MIN_AHEAD).date()
    if covered is None:
        return CheckResult("kalender", CheckStatus.FAILED, "Marktkalender ist leer")
    if covered[1] < needed:
        return CheckResult(
            "kalender",
            CheckStatus.FAILED,
            f"reicht nur bis {covered[1]}, benötigt bis {needed} (fetch nutzt sonst den Rückfall)",
        )
    return CheckResult("kalender", CheckStatus.OK, f"{covered[0]} bis {covered[1]}")
