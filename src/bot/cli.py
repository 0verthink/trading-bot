"""CLI-Einstieg: `uv run bot <befehl>`.

migrate   Datenbank anlegen/migrieren
backfill  Komplett-Load: Tageskerzen (2 J.), Stundenkerzen (30 T.), News (30 T.)
fetch     Intraday: Stundenkerzen + News inkrementell, nur während der Handelszeit
daily     Nach Börsenschluss: Tageskerzen Full Refresh, Stunden + News inkrementell
status    Überblick über den Datenbestand und die letzten Abrufe
backup    Konsistente Sicherung der DB nach <db-Ordner>/backups (behält die letzten 14)
check     Prüft Vollständigkeit/Aktualität der Daten und Sicherungen, Exit 1 bei Problemen
notify    Fehlermeldung per ntfy (aufgerufen von bot-notify@.service), --test für eine Probe
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from bot.config import (
    DEFAULT_CONFIG_PATH,
    AppConfig,
    ConfigError,
    load_config,
    load_ntfy_settings,
    load_secrets,
)
from bot.logging_setup import setup_logging
from bot.storage import open_storage
from bot.timeutil import utcnow

log = logging.getLogger("bot")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="bot", description="Trading-Bot Datengrundlage")
    parser.add_argument("--config", type=Path, default=None, help="Pfad zu config.yaml")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="Datenbank-Migrationen anwenden")
    sub.add_parser("status", help="Datenbestand anzeigen")
    backup = sub.add_parser("backup", help="Konsistente Sicherung der Datenbank")
    backup.add_argument(
        "--dir", type=Path, default=None, help="Zielverzeichnis (Standard: <db-Ordner>/backups)"
    )
    backup.add_argument("--keep", type=int, default=14, help="Anzahl aufzubewahrender Sicherungen")
    check = sub.add_parser("check", help="Datenbestand und Sicherungen prüfen")
    check.add_argument(
        "--backup-dir", type=Path, default=None, help="Sicherungen (Standard: <db-Ordner>/backups)"
    )
    notify = sub.add_parser("notify", help="Fehlermeldung per ntfy senden")
    target = notify.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "unit", nargs="?", help="Fehlgeschlagene systemd-Unit, z. B. bot-daily.service"
    )
    target.add_argument("--test", action="store_true", help="Testnachricht senden")

    for name, help_text in (
        ("backfill", "Komplettes Zeitfenster laden (Upsert)"),
        ("fetch", "Intraday-Update (Stundenkerzen + News)"),
        ("daily", "Tages-Update nach Börsenschluss"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--symbols", help="Teilmenge der Watchlist, z. B. AAPL,MSFT")
        p.add_argument("--no-news", action="store_true", help="News überspringen")
        if name == "fetch":
            p.add_argument(
                "--force", action="store_true", help="Auch außerhalb der Handelszeit abrufen"
            )
    return parser.parse_args(argv)


def _select_symbols(config: AppConfig, raw: str | None) -> list[str]:
    if not raw:
        return config.all_symbols
    wanted = [s.strip().upper() for s in raw.split(",") if s.strip()]
    unknown = [s for s in wanted if s not in config.all_symbols]
    if unknown:
        raise ConfigError(f"Nicht in der Watchlist: {', '.join(unknown)}")
    return wanted


def _config_path(args: argparse.Namespace) -> Path:
    return Path(args.config or os.environ.get("BOT_CONFIG", DEFAULT_CONFIG_PATH))


def _env_file(args: argparse.Namespace) -> Path:
    """.env liegt neben der config.yaml."""
    return _config_path(args).resolve().parent / ".env"


def _run_data_job(args: argparse.Namespace, config: AppConfig) -> int:
    from bot.data.alpaca_source import AlpacaDataSource
    from bot.data.market_calendar import build_alpaca_calendar, is_market_open, market_clock
    from bot.data.service import DataService

    secrets = load_secrets(_env_file(args))
    symbols = _select_symbols(config, args.symbols)
    calendar = build_alpaca_calendar(config, secrets)
    storage = open_storage(config.storage, config.market.tz)
    try:
        service = DataService(
            config,
            AlpacaDataSource(config.alpaca, secrets, config.retry),
            storage,
            job=args.command,
            calendar=calendar,
        )
        log.info(
            "Starte '%s' für %d Symbole (feed=%s, adjustment=%s)",
            args.command,
            len(symbols),
            config.alpaca.feed,
            config.alpaca.adjustment,
        )
        if args.command == "backfill":
            report = service.backfill(symbols, news=not args.no_news)
        elif args.command == "daily":
            report = service.daily(symbols, news=not args.no_news)
        else:
            market = market_clock(storage, calendar, config.market.tz)
            grace = timedelta(minutes=config.market.close_grace_minutes)
            if not args.force and not is_market_open(market, utcnow(), config.market.tz, grace):
                service.log_skipped(symbols, "Markt geschlossen")
                return 0
            report = service.intraday(symbols, news=not args.no_news)
    finally:
        storage.close()

    log.info(
        "Fertig: Bars %d neu / %d aktualisiert, News %d neu / %d bekannt, %d Fehler",
        report.bars_inserted,
        report.bars_updated,
        report.news_inserted,
        report.news_updated,
        len(report.errors),
    )
    return 1 if report.failed else 0


def _default_backup_dir(config: AppConfig) -> Path:
    return config.storage.sqlite_path.parent / "backups"


def _backup(config: AppConfig, target_dir: Path | None, keep: int) -> int:
    db_path = config.storage.sqlite_path
    target_dir = target_dir or _default_backup_dir(config)
    target = target_dir / f"{db_path.stem}-{utcnow():%Y%m%dT%H%M%SZ}.db"
    storage = open_storage(config.storage, config.market.tz)
    try:
        storage.backup_to(target)
    finally:
        storage.close()
    log.info("Sicherung erstellt: %s (%.1f MB)", target, target.stat().st_size / 1e6)
    old = sorted(target_dir.glob(f"{db_path.stem}-*.db"))[:-keep] if keep > 0 else []
    for path in old:
        path.unlink()
        log.info("Alte Sicherung gelöscht: %s", path.name)
    return 0


def _check(config: AppConfig, backup_dir: Path | None) -> int:
    from bot.health import CheckStatus, run_checks

    storage = open_storage(config.storage, config.market.tz)
    try:
        results = run_checks(config, storage, utcnow(), backup_dir or _default_backup_dir(config))
    finally:
        storage.close()
    for r in results:
        level = logging.ERROR if r.status is CheckStatus.FAILED else logging.INFO
        log.log(level, "%-12s %-13s %s", r.status, r.name, r.detail)
    failed = [r.name for r in results if r.status is CheckStatus.FAILED]
    if failed:
        log.error("Prüfung fehlgeschlagen: %s", ", ".join(failed))
        return 1
    log.info("Alle Prüfungen bestanden")
    return 0


def _notify(args: argparse.Namespace) -> int:
    """Läuft ohne config.yaml: Die Meldung soll auch bei kaputter Konfiguration rausgehen."""
    from bot.notify import FailureInfo, build_failure_message, read_journal, send_ntfy

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(name)s: %(message)s")
    settings = load_ntfy_settings(_env_file(args))
    host = socket.gethostname()
    if args.test:
        send_ntfy(
            settings,
            "trading-bot: Testnachricht",
            f"Host: {host}\nBenachrichtigung funktioniert.",
            priority=3,
            tags=("white_check_mark",),
        )
    else:
        info = FailureInfo.from_env(args.unit, os.environ)
        title, text = build_failure_message(info, host, read_journal(info))
        send_ntfy(settings, title, text)
    log.info("ntfy-Nachricht gesendet an Topic %s", settings.topic)
    return 0


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "notify":
        return _notify(args)
    config = load_config(_config_path(args))
    setup_logging(config.logging)
    if args.command == "migrate":
        open_storage(config.storage, config.market.tz).close()
        log.info("Datenbank aktuell: %s", config.storage.sqlite_path)
        return 0
    if args.command == "backup":
        return _backup(config, args.dir, args.keep)
    if args.command == "check":
        return _check(config, args.backup_dir)
    if args.command == "status":
        storage = open_storage(config.storage, config.market.tz)
        try:
            print(json.dumps(storage.summary(), indent=2, ensure_ascii=False))
        finally:
            storage.close()
        return 0
    return _run_data_job(args, config)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        return _dispatch(args)
    except ConfigError as exc:
        print(f"Konfigurationsfehler: {exc}", file=sys.stderr)
        return 2
    except Exception:
        log.exception("Unerwarteter Fehler")
        return 1


if __name__ == "__main__":
    sys.exit(main())
