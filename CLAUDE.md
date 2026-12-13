# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Projektsprache ist **Deutsch**: Code-Kommentare, Docstrings, Log-Meldungen, README und Commit-Messages sind deutsch. Neue Texte ebenso halten.

Wenn `HANDOFF.md` existiert, lies sie zu Beginn jeder Session und arbeite dort weiter.

## Befehle

Tooling läuft über [uv](https://docs.astral.sh/uv/) (Python 3.12).

```bash
uv sync                                   # venv + Abhängigkeiten (inkl. dev)
uv run pytest                             # alle Tests (API ist gemockt, kein Netz nötig)
uv run pytest tests/test_service.py::test_name   # einzelner Test
uv run ruff check . && uv run ruff format .      # Lint + Format
uv run mypy src                           # strict, mit pydantic-Plugin
```

CLI (Einstieg `bot.cli:main`): `uv run bot migrate | backfill | fetch | daily | status | backup | check | notify`. Teilmenge zum Testen: `uv run bot backfill --symbols AAPL,MSFT --no-news`. `fetch` ohne `--force` läuft nur zur Handelszeit. Alle Datenbefehle brauchen echte Paper-Keys in `.env`; Platzhalter aus `.env.example` werden mit Fehler abgelehnt.

## Architektur

Bisher existiert nur die **Datengrundlage**: Kurse (1Day, 1Hour) und News von Alpaca → SQLite (`data/bot.db`). `strategies/`, `agents/`, `risk/` und `broker/base.py` sind Platzhalter; ihre README-Dateien legen die verbindlichen Regeln für die spätere Implementierung fest (Strategien lesen nur über Repository-Protocols, erzeugen Signale statt Orders; Agenten platzieren nie Orders; jede Order läuft durch `risk/`).

Datenfluss: `cli.py` baut `AlpacaDataSource` (implementiert `data/source.py:MarketDataSource`) + `Storage` + Kalender und übergibt sie an `data/service.py:DataService`. Der Service entscheidet pro Symbol/Timeframe den Modus (`backfill` / `full_refresh` / `incremental`), lädt in Batches und schreibt jeden Schritt in `fetch_log`. Fehler einzelner Batches brechen den Lauf nicht ab, landen aber in `RunReport.errors` → Exit-Code 1.

Wichtige, nicht offensichtliche Regeln:

- **Zeit:** In der DB immer UTC-Strings (`YYYY-MM-DDTHH:MM:SSZ`), nur über `timeutil.to_db`/`from_db`. Marktlogik in `America/New_York`. Tagesbezogene Auswertungen über `bars.trade_date`, nie über das UTC-Datum. `DataService` bekommt die Uhr als `clock`-Parameter injiziert. Tests nutzen den festen Zeitpunkt `NOW` aus `tests/conftest.py`, nie die echte Uhr. Ruff-Regel `DTZ` ist aktiv: keine naiven Datetimes.
- **Tages- und Stundenkerzen werden bei `daily` ab einem festen `data.*.start_date` komplett neu geladen** (Full Refresh), weil Alpaca bei Splits/Dividenden die gesamte Historie bereinigt. Kein rollierendes Fenster (`backfill_days` wurde deshalb entfernt und wird mit Fehler abgelehnt). Nicht wegoptimieren. Inkrementell (`fetch`) = ab letzter Kerze minus eine Kerze; News immer inkrementell ab dem `range_end` des letzten erfolgreichen News-Abrufs dieser Ticker (`fetch_log`) minus 1 h.
- **Marktkalender:** `market_calendar` enthält nur echte Alpaca-Daten (nie geratene Zeiten). Der View `bars_with_session` (Migration 003) leitet daraus `session`/`is_regular_hours` ab. `bot fetch` prüft die Handelszeit über gespeicherten Kalender → Live-Kalender → Mo–Fr 09:30–16:00 als Rückfall.
- **Benchmarks:** Watchlist-Einträge mit `role: benchmark` (SPY, QQQ) werden geladen, sind aber nicht in `AppConfig.tradable_symbols`. `news_aliases` ordnet News eines Alias-Tickers (z. B. GOOG) dem Watchlist-Symbol (GOOGL) zu (`DataService._canonical`).
- **Paper-only-Sperre:** `broker/safety.py:create_trading_client()` ist der einzige erlaubte Weg zu einem Alpaca-`TradingClient`. Live-URL ohne `allow_live` → `LiveTradingNotAllowedError`, fremde URL → `EndpointNotAllowedError`. Diese Fehler dürfen nirgends still abgefangen werden (auch nicht im Kalender-Fallback). Tests dafür in `tests/test_safety_config_retry.py`.
- **Storage:** `storage/repository.py` definiert Protocols (`BarRepository`, `NewsRepository`, `CalendarRepository`, `FetchLogRepository`, zusammen `Storage`); `sqlite.py` implementiert sie mit Upserts. Ein späterer Postgres-Wechsel ist vorgesehen, deshalb keine SQLite-Spezifika außerhalb von `storage/`.
- **Migrationen:** neue Datei `storage/sql/sqlite/NNN_name.sql` oder `NNN_name.py` (mit `upgrade(conn)`, für Datenumwandlungen). Werden automatisch beim Öffnen angewendet, jede in eigener Transaktion. Bestehende Migrationen nie ändern.
- `models.py` enthält eigene Datentypen (`Bar`, `NewsItem`, `Timeframe`, …), unabhängig vom alpaca-SDK. SDK-Typen nicht über `data/alpaca_source.py` hinaus durchreichen.

Tests: `tests/conftest.py` liefert `FakeSource` (gemockte Datenquelle mit `fail_symbols` zum Simulieren von API-Fehlern), `make_config`, `make_bar`, `make_news` und eine `storage`-Fixture auf temporärer SQLite-DB.

## Deployment

Ziel ist ein Debian-12-LXC (Proxmox): `deploy/setup-debian.sh` richtet Benutzer, Code unter `/opt/trading-bot` und systemd-Timer (`bot-fetch`, `bot-daily`, `bot-backup`, `bot-check`) ein. `bot check` (`health.py`) liest nur DB und Sicherungsordner; die Uhrzeit-Annahmen dort (`DAILY_READY_AT` 17:30, Sicherung < 26 h) hängen an den Timer-Zeiten und müssen bei deren Änderung mit angepasst werden. Jeder Dienst hat `OnFailure=bot-notify@%n.service` → `bot notify` (ntfy, `NTFY_URL` in `.env`). `bot notify` läuft absichtlich ohne `config.yaml` und versendet per `urllib` statt alpaca-py/requests, damit die Meldung auch bei kaputter Konfiguration rausgeht. Neue Dienste bekommen ebenfalls diese `OnFailure=`-Zeile. Details in `deploy/DEPLOY.md`. Achtung: `/data/` und `/logs/` sind in `.gitignore` root-verankert, damit `src/bot/data/` nicht erfasst wird.
