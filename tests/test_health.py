from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from bot.cli import main
from bot.config import AppConfig
from bot.data.market_calendar import StoredCalendar
from bot.health import CheckResult, CheckStatus, last_completed_trading_day, run_checks
from bot.models import FetchStatus, Timeframe, TradingSession
from bot.storage.sqlite import SQLiteStorage
from bot.timeutil import MARKET_TZ, to_db
from tests.conftest import make_bar, make_config

NY = MARKET_TZ
# Freitag, 04.12.2026, 18:30 New York – Zeitpunkt des bot-check.timer
CHECK_TIME = datetime(2026, 12, 4, 23, 30, tzinfo=UTC)
HOLIDAYS = {date(2026, 11, 26), date(2026, 12, 25), date(2027, 1, 1)}
SYMBOLS = ("AAPL", "MSFT", "SPY")


def ny(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), NY)


def add_calendar(storage: SQLiteStorage, start: date, end: date) -> None:
    sessions = []
    day = start
    while day <= end:
        if day.weekday() < 5 and day not in HOLIDAYS:
            sessions.append(TradingSession(day, ny(day, 9, 30), ny(day, 16)))
        day += timedelta(days=1)
    storage.upsert_market_sessions(sessions)


def add_log(
    storage: SQLiteStorage,
    *,
    job: str = "daily",
    kind: str = "bars",
    timeframe: Timeframe | None = Timeframe.DAY,
    status: FetchStatus = FetchStatus.OK,
    started: datetime,
    finished: datetime | None = None,
    error: str | None = None,
) -> None:
    """fetch_log-Eintrag mit festen Zeiten (log_start nutzt die echte Uhr)."""
    with storage.conn:
        storage.conn.execute(
            "INSERT INTO fetch_log (job, kind, timeframe, mode, symbols, started_at, "
            "finished_at, status, error) VALUES (?, ?, ?, 'incremental', 'AAPL', ?, ?, ?, ?)",
            (
                job,
                kind,
                str(timeframe) if timeframe else None,
                to_db(started),
                to_db(finished) if finished else None,
                str(status),
                error,
            ),
        )


def add_daily_bars(storage: SQLiteStorage, day: date, symbols: tuple[str, ...] = SYMBOLS) -> None:
    ts = datetime.combine(day, time(5), UTC)  # Alpaca: Tageskerze beginnt 00:00 New York
    storage.upsert_bars([make_bar(s, ts) for s in symbols], feed="iex", adjustment="all")


def add_hourly_bars(
    storage: SQLiteStorage, ts: datetime, symbols: tuple[str, ...] = SYMBOLS
) -> None:
    storage.upsert_bars(
        [make_bar(s, ts, timeframe=Timeframe.HOUR) for s in symbols], feed="iex", adjustment="all"
    )


def write_backup(backup_dir: Path, stamp: datetime) -> None:
    backup_dir.mkdir(parents=True, exist_ok=True)
    (backup_dir / f"bot-{stamp.astimezone(UTC):%Y%m%dT%H%M%SZ}.db").write_bytes(b"x")


@pytest.fixture
def healthy(storage: SQLiteStorage, tmp_path: Path) -> Path:
    """Zustand nach einem normalen Freitag: daily 17:00, Sicherung 18:00 New York."""
    friday = date(2026, 12, 4)
    add_calendar(storage, date(2026, 11, 2), date(2027, 2, 26))
    add_daily_bars(storage, date(2026, 12, 3))
    add_daily_bars(storage, friday)
    add_hourly_bars(storage, ny(friday, 15))
    add_log(storage, job="fetch", kind="news", timeframe=None, started=ny(friday, 15))
    add_log(storage, started=ny(friday, 17), finished=ny(friday, 17, 1))
    backup_dir = tmp_path / "backups"
    write_backup(backup_dir, ny(friday, 18))
    return backup_dir


def check(
    storage: SQLiteStorage,
    backup_dir: Path,
    now: datetime = CHECK_TIME,
    config: AppConfig | None = None,
) -> dict[str, CheckResult]:
    results = run_checks(config or make_config(), storage, now, backup_dir)
    return {r.name: r for r in results}


def statuses(results: dict[str, CheckResult]) -> dict[str, CheckStatus]:
    return {name: r.status for name, r in results.items()}


# --- Gesamtbild ------------------------------------------------------------------------------


def test_healthy_state_passes(storage: SQLiteStorage, healthy: Path) -> None:
    results = check(storage, healthy)
    assert set(statuses(results).values()) == {CheckStatus.OK}, results
    assert list(results) == [
        "fetch_log",
        "tageskerzen",
        "stundenkerzen",
        "daily-lauf",
        "sicherung",
        "kalender",
    ]


def test_empty_database_fails_without_crashing(storage: SQLiteStorage, tmp_path: Path) -> None:
    results = check(storage, tmp_path / "backups")
    assert statuses(results) == {
        "fetch_log": CheckStatus.OK,
        "tageskerzen": CheckStatus.FAILED,
        "stundenkerzen": CheckStatus.FAILED,
        "daily-lauf": CheckStatus.FAILED,
        "sicherung": CheckStatus.FAILED,
        "kalender": CheckStatus.FAILED,
    }
    assert "nicht im gespeicherten Marktkalender" in results["tageskerzen"].detail


def test_crashing_check_counts_as_failed(
    storage: SQLiteStorage, healthy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_: object) -> None:
        raise RuntimeError("DB weg")

    monkeypatch.setattr(storage, "calendar_range", boom)
    result = check(storage, healthy)["kalender"]
    assert result.status is CheckStatus.FAILED
    assert "DB weg" in result.detail


# --- letzter abgeschlossener Handelstag ------------------------------------------------------


@pytest.mark.parametrize(
    ("local_now", "expected"),
    [
        (ny(date(2026, 12, 4), 18, 30), date(2026, 12, 4)),  # Fr nach daily
        (ny(date(2026, 12, 4), 17, 15), date(2026, 12, 3)),  # Fr, daily evtl. noch nicht fertig
        (ny(date(2026, 12, 4), 10), date(2026, 12, 3)),  # Fr während der Handelszeit
        (ny(date(2026, 12, 5), 18, 30), date(2026, 12, 4)),  # Sa
        (ny(date(2026, 12, 7), 8), date(2026, 12, 4)),  # Mo früh
        (ny(date(2026, 11, 27), 8), date(2026, 11, 25)),  # Tag nach Thanksgiving
    ],
)
def test_last_completed_trading_day(
    storage: SQLiteStorage, local_now: datetime, expected: date
) -> None:
    add_calendar(storage, date(2026, 11, 2), date(2027, 2, 26))
    assert last_completed_trading_day(StoredCalendar(storage), local_now) == expected


# --- fetch_log -------------------------------------------------------------------------------


def test_error_in_last_24h_fails(storage: SQLiteStorage, healthy: Path) -> None:
    add_log(
        storage,
        job="fetch",
        kind="bars",
        timeframe=Timeframe.HOUR,
        status=FetchStatus.ERROR,
        started=CHECK_TIME - timedelta(hours=5),
        finished=CHECK_TIME - timedelta(hours=5),
        error="APIError 500",
    )
    result = check(storage, healthy)["fetch_log"]
    assert result.status is CheckStatus.FAILED
    assert "1 Fehler in 24 h" in result.detail
    assert "fetch/bars/1Hour" in result.detail
    assert "APIError 500" in result.detail


def test_error_older_than_24h_is_ignored(storage: SQLiteStorage, healthy: Path) -> None:
    add_log(
        storage,
        status=FetchStatus.ERROR,
        started=CHECK_TIME - timedelta(hours=25),
        error="alt",
    )
    assert check(storage, healthy)["fetch_log"].status is CheckStatus.OK


def test_stuck_running_entry_fails(storage: SQLiteStorage, healthy: Path) -> None:
    add_log(storage, status=FetchStatus.RUNNING, started=CHECK_TIME - timedelta(hours=2))
    add_log(storage, status=FetchStatus.RUNNING, started=CHECK_TIME - timedelta(minutes=10))
    result = check(storage, healthy)["fetch_log"]
    assert result.status is CheckStatus.FAILED
    assert "1 hängende Läufe" in result.detail


def test_many_errors_are_truncated(storage: SQLiteStorage, healthy: Path) -> None:
    for i in range(8):
        add_log(
            storage,
            status=FetchStatus.ERROR,
            started=CHECK_TIME - timedelta(hours=1, minutes=i),
            error=f"e{i}",
        )
    assert "(+3 weitere)" in check(storage, healthy)["fetch_log"].detail


# --- Tageskerzen / Stundenkerzen -------------------------------------------------------------


def test_stale_and_missing_daily_bars_fail(storage: SQLiteStorage, tmp_path: Path) -> None:
    add_calendar(storage, date(2026, 11, 2), date(2027, 2, 26))
    add_daily_bars(storage, date(2026, 12, 4), ("AAPL",))
    add_daily_bars(storage, date(2026, 12, 3), ("MSFT",))
    result = check(storage, tmp_path)["tageskerzen"]
    assert result.status is CheckStatus.FAILED
    assert result.detail == "erwartet bis 2026-12-04, veraltet: MSFT (2026-12-03), SPY (keine)"


def test_daily_bars_of_today_not_required_before_daily_ran(
    storage: SQLiteStorage, healthy: Path
) -> None:
    with storage.conn:
        storage.conn.execute(
            "DELETE FROM bars WHERE timeframe = '1Day' AND trade_date = '2026-12-04'"
        )
    during_day = ny(date(2026, 12, 4), 14)
    assert check(storage, healthy, now=during_day)["tageskerzen"].status is CheckStatus.OK
    assert check(storage, healthy)["tageskerzen"].status is CheckStatus.FAILED


def test_hourly_skipped_on_weekend_and_early_morning(storage: SQLiteStorage, healthy: Path) -> None:
    saturday = check(storage, healthy, now=ny(date(2026, 12, 5), 18, 30))["stundenkerzen"]
    assert saturday.status is CheckStatus.SKIPPED
    early = check(storage, healthy, now=ny(date(2026, 12, 4), 10, 30))["stundenkerzen"]
    assert early.status is CheckStatus.SKIPPED


def test_hourly_bars_missing_today_fail(storage: SQLiteStorage, healthy: Path) -> None:
    monday = date(2026, 12, 7)
    add_hourly_bars(storage, ny(monday, 11), ("AAPL", "SPY"))
    add_hourly_bars(storage, ny(monday, 8), ("MSFT",))  # nur Vorbörse
    result = check(storage, healthy, now=ny(monday, 13))["stundenkerzen"]
    assert result.status is CheckStatus.FAILED
    assert result.detail == "keine Kerze seit Eröffnung 2026-12-07: MSFT"


# --- daily-Lauf, Sicherung, Kalender ---------------------------------------------------------


def test_daily_run_before_close_fails(storage: SQLiteStorage, healthy: Path) -> None:
    with storage.conn:
        storage.conn.execute("DELETE FROM fetch_log WHERE job = 'daily'")
    add_log(storage, started=ny(date(2026, 12, 3), 17), finished=ny(date(2026, 12, 3), 17, 1))
    result = check(storage, healthy)["daily-lauf"]
    assert result.status is CheckStatus.FAILED
    assert "2026-12-03 17:01 New York" in result.detail


def test_failed_daily_run_does_not_count(storage: SQLiteStorage, healthy: Path) -> None:
    with storage.conn:
        storage.conn.execute("DELETE FROM fetch_log WHERE job = 'daily'")
    friday = date(2026, 12, 4)
    add_log(storage, status=FetchStatus.ERROR, started=ny(friday, 17), finished=ny(friday, 17, 1))
    result = check(storage, healthy)["daily-lauf"]
    assert result.status is CheckStatus.FAILED
    assert result.detail == "noch nie erfolgreich gelaufen"


def test_old_backup_fails(storage: SQLiteStorage, healthy: Path) -> None:
    later = CHECK_TIME + timedelta(hours=26, minutes=30)  # Sicherung 23:00 UTC -> 27 h alt
    result = check(storage, healthy, now=later)["sicherung"]
    assert result.status is CheckStatus.FAILED
    assert "27 h alt" in result.detail


def test_backup_ignores_foreign_files(storage: SQLiteStorage, healthy: Path) -> None:
    for path in healthy.iterdir():
        path.unlink()
    (healthy / "bot-kaputt.db").write_bytes(b"x")
    (healthy / "bot-20261204T230000Z.db.tmp").write_bytes(b"x")
    assert check(storage, healthy)["sicherung"].status is CheckStatus.FAILED


def test_calendar_must_reach_30_days_ahead(storage: SQLiteStorage, healthy: Path) -> None:
    with storage.conn:
        storage.conn.execute("DELETE FROM market_calendar WHERE trade_date > '2026-12-31'")
    result = check(storage, healthy)["kalender"]
    assert result.status is CheckStatus.FAILED
    assert "benötigt bis 2027-01-03" in result.detail


# --- CLI -------------------------------------------------------------------------------------


def _cli_setup(tmp_path: Path) -> tuple[Path, SQLiteStorage]:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "storage:\n  sqlite_path: data/bot.db\nlogging:\n  dir: logs\nwatchlist:\n"
        + "".join(f"  - symbol: {s}\n" for s in SYMBOLS),
        encoding="utf-8",
    )
    return cfg, SQLiteStorage.open(tmp_path / "data" / "bot.db")


def test_cli_check_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg, storage = _cli_setup(tmp_path)
    monkeypatch.setattr("bot.cli.utcnow", lambda: CHECK_TIME)
    try:
        friday = date(2026, 12, 4)
        add_calendar(storage, date(2026, 11, 2), date(2027, 2, 26))
        add_daily_bars(storage, friday)
        add_hourly_bars(storage, ny(friday, 15))
        add_log(storage, started=ny(friday, 17), finished=ny(friday, 17, 1))
    finally:
        storage.close()

    # Sicherung fehlt -> Exit 1, Fehlerzeile im Log (stdout = Journal)
    assert main(["--config", str(cfg), "check"]) == 1
    out = capsys.readouterr().out
    assert "ERROR   bot: FEHLER       sicherung" in out
    assert "Prüfung fehlgeschlagen: sicherung" in out

    write_backup(tmp_path / "data" / "backups", ny(friday, 18))
    assert main(["--config", str(cfg), "check"]) == 0
    out = capsys.readouterr().out
    assert "FEHLER" not in out
    assert "Alle Prüfungen bestanden" in out
