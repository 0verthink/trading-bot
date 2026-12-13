# Trading-Bot – Datengrundlage

Ruft für eine Watchlist von US-Aktien regelmäßig **Kursdaten** (Tages- und Stundenkerzen) und **News** von Alpaca ab und speichert sie in SQLite. Das ist der erste Baustein eines KI-gestützten Trading-Bots im **Paper Trading**. Orders, Strategien und Agenten gibt es noch nicht, die Struktur dafür ist aber angelegt.

## Überblick

```
config.yaml                 Watchlist (inkl. Benchmarks), Feed, Zeitfenster, Pfade
.env                        ALPACA_API_KEY / ALPACA_SECRET_KEY, NTFY_URL (nie committen)
src/bot/
  cli.py                    Einstieg: bot migrate | backfill | fetch | daily | status | backup | check | notify
  health.py                 Prüfungen für `bot check` (nur DB + Sicherungsordner)
  config.py                 YAML + .env, validiert mit Pydantic
  models.py                 eigene Modelle (Bar, NewsItem, …), unabhängig vom SDK
  retry.py                  Backoff mit Jitter (429, 5xx, Netzwerkfehler)
  notify.py                 Fehlermeldungen per ntfy (nur Standardbibliothek)
  data/
    source.py               Interface MarketDataSource
    alpaca_source.py        Implementierung mit alpaca-py
    market_calendar.py      Handelszeiten über den Alpaca-Kalender (Feiertage, kurze Tage)
    service.py              Abruflogik: backfill / full_refresh / incremental
  storage/
    repository.py           Repository-Interfaces (Protocols)
    sqlite.py               SQLite-Implementierung (Upserts)
    migrations.py           Runner für versionierte Migrationen (.sql oder .py)
    sql/sqlite/             001_initial.sql … 004_fetch_log_lookup.sql
  broker/                   abstraktes Broker-Interface + Paper-only-Sperre
  strategies/ agents/ risk/ Platzhalter mit README
deploy/systemd/             Service- und Timer-Units
tests/                      pytest (API gemockt)
```

## Setup (lokal)

Voraussetzung: [uv](https://docs.astral.sh/uv/). Python 3.12 installiert uv bei Bedarf selbst (alpaca-py 0.45 braucht mindestens 3.10).

```bash
uv sync                      # venv + Abhängigkeiten
cp .env.example .env         # Paper-Keys eintragen (Alpaca Dashboard -> Paper Account -> API Keys)
uv run bot migrate           # legt data/bot.db an
uv run bot backfill          # erster Komplett-Load ab data.*.start_date (Kerzen + News)
uv run bot status            # Überblick
```

Teilmengen zum Testen: `uv run bot backfill --symbols AAPL,MSFT --no-news`

## Befehle

| Befehl | Was passiert | Wann |
|---|---|---|
| `bot backfill` | Tageskerzen, Stundenkerzen und News: komplettes Fenster laden (Upsert) | einmalig bzw. manuell |
| `bot fetch` | Stundenkerzen + News **inkrementell**. Prüft anhand des gespeicherten Marktkalenders, ob der Markt offen ist (inkl. Feiertagen, verkürzten Tagen und 15 Min. Kulanz nach Schluss). Sonst nur ein `skipped`-Eintrag. `--force` umgeht die Prüfung. | alle 30 Min. während der Handelszeit |
| `bot daily` | Marktkalender aktualisieren, Tages- und Stundenkerzen **Full Refresh** (ab `start_date` neu laden und überschreiben), News inkrementell | täglich nach Börsenschluss |
| `bot status` | Zeilen pro Timeframe, Zeitraum, News-Anzahl, letzte 10 `fetch_log`-Einträge | jederzeit |
| `bot migrate` | Schema-Migrationen anwenden (passiert sonst automatisch) | nach Updates |
| `bot backup [--keep 14]` | konsistente Sicherung nach `data/backups/` (SQLite-Backup-API), alte Sicherungen rotieren | täglich per Timer |
| `bot check` | Prüft: Fehler oder hängende Läufe in `fetch_log` (24 h), Tageskerzen aller Symbole bis zum letzten abgeschlossenen Handelstag, Stundenkerzen von heute (an Handelstagen ab 2 h nach Eröffnung), letzter erfolgreicher `daily` nach Schluss, neueste Sicherung < 26 h, Kalender ≥ 30 Tage voraus. Exit 1 bei einem FEHLER. Braucht keine API-Keys. | täglich 18:30 per Timer |
| `bot notify <unit>` | Fehlermeldung per ntfy mit den letzten Journal-Zeilen der Unit. Braucht `NTFY_URL` in `.env`, aber keine gültige `config.yaml`. `--test` schickt eine Probenachricht. | automatisch über `bot-notify@.service` |

Exit-Code 1, wenn ein Abruf fehlgeschlagen ist. Andere Symbole/Batches laufen trotzdem weiter, und systemd zeigt den Lauf als fehlgeschlagen an. Im Container löst das per `OnFailure=` eine ntfy-Meldung aus.

## Datenmodell

Alle Zeitstempel werden in **UTC** gespeichert (`YYYY-MM-DDTHH:MM:SSZ`). Für die Marktlogik gilt `America/New_York`.

| Tabelle | Schlüssel | Inhalt |
|---|---|---|
| `bars` | `(symbol, timeframe, ts)` | OHLCV, trade_count, vwap, feed, adjustment, fetched_at, **trade_date** |
| `news` | `id` (Alpaca-News-ID) | created_at, updated_at, headline, summary, author, source, url |
| `news_symbols` | `(news_id, symbol)` | Zuordnung News ↔ Symbole |
| `market_calendar` | `trade_date` | reguläre Eröffnung/Schluss in UTC (aus Alpaca, inkl. verkürzter Tage) |
| `fetch_log` | `id` | job, kind (`bars`/`news`/`calendar`), timeframe, **mode** (`backfill`/`full_refresh`/`incremental`), Symbole, Zeitraum, Status (`ok`/`error`/`skipped`), Zeilen, Fehlertext |
| `schema_version` | `version` | angewendete Migrationen |

### Handelstag: `trade_date`

`bars.trade_date` ist der Handelstag in **America/New_York** (`YYYY-MM-DD`, in Postgres später `DATE`). **Für Auswertungen nach Tagen immer `trade_date` verwenden, nicht den UTC-Zeitstempel.** Eine Tageskerze ist auf Mitternacht New York datiert (Winter `05:00Z`, Sommer `04:00Z`). Eine nachbörsliche Stundenkerze um 19:00 ET liegt in UTC schon auf dem Folgetag (`00:00Z`). Die Spalte wird für alle Timeframes befüllt.

### Handelsphase: View `bars_with_session`

Der View `bars_with_session` enthält alle Spalten von `bars` plus `session` und `is_regular_hours` (nur für Stundenkerzen, sonst `NULL`). Grundlage ist der gespeicherte Alpaca-Kalender. Dadurch werden verkürzte Handelstage richtig eingeordnet, etwa der Schluss um 13:00 nach Thanksgiving.

| `session` | Bedeutung |
|---|---|
| `pre` | Kerze endet vor oder genau mit der Eröffnung |
| `regular` | Kerze liegt vollständig in der regulären Handelszeit (`is_regular_hours = 1`) |
| `post` | Kerze beginnt mit oder nach dem Schluss |
| `mixed` | Kerze überlappt Eröffnung oder Schluss. Bei 1h-Kerzen ist das immer die 09:00-ET-Kerze (09:00–10:00 enthält die Eröffnung 09:30). |
| `unknown` | für diesen Handelstag kein Kalendereintrag (wird beim nächsten Lauf ergänzt) |

### Marktkalender

`market_calendar` enthält alle Handelstage ab dem frühesten `data.*.start_date` **plus 12 Monate im Voraus** (`market.calendar_days_ahead`). Tage ohne Eintrag sind Wochenenden oder Feiertage. `bot backfill` und `bot daily` schreiben den kompletten Zeitraum jedes Mal neu, mit einem einzigen Request (`fetch_log.kind = 'calendar'`). Dadurch kommen Korrekturen von Alpaca automatisch an, etwa kurzfristig angesetzte Schließtage. In die DB kommen nur echte Kalenderdaten, nie geratene Zeiten.

`bot fetch` entscheidet anhand dieses Kalenders, ob gerade Handelszeit ist. Die Reihenfolge:
1. gespeicherter Kalender (Normalfall, kein API-Aufruf)
2. Alpaca-Kalender live, falls der Tag außerhalb des gespeicherten Zeitraums liegt
3. Mo–Fr 09:30–16:00 als letzte Rückfallebene

Beispiele:

```sql
-- Tagesschlusskurse nach Handelstag
SELECT trade_date, close FROM bars WHERE symbol = 'AAPL' AND timeframe = '1Day' ORDER BY trade_date DESC LIMIT 5;
-- Nur reguläre Handelszeit
SELECT trade_date, ts, close FROM bars_with_session WHERE symbol = 'AAPL' AND session = 'regular';
-- Letzte Abrufe
SELECT started_at, job, kind, timeframe, mode, status, rows, error FROM fetch_log ORDER BY id DESC LIMIT 20;
-- News zu NVDA
SELECT n.created_at, n.headline FROM news n JOIN news_symbols s ON s.news_id = n.id
WHERE s.symbol = 'NVDA' ORDER BY n.created_at DESC LIMIT 10;
```

### Warum ein täglicher Full Refresh?

Mit `adjustment: all` (bzw. `split`/`dividend`) bereinigt Alpaca bei jedem Split oder jeder Dividende **die komplette Historie**. Würde man nur ab `MAX(ts)` nachladen, lägen alte unbereinigte und neue bereinigte Kurse gemischt in der DB. Deshalb lädt `bot daily` Tages- und Stundenkerzen jedes Mal ab `data.*.start_date` komplett neu und überschreibt sie per Upsert. Im `fetch_log` steht dafür `mode = full_refresh`.

Das Startdatum ist **fest**, kein rollierendes Fenster. Mit einem Fenster („letzte 730 Tage“) fielen ältere Kerzen aus dem Refresh heraus, blieben aber in der DB. Nach dem nächsten Split lägen dann wieder unbereinigte und bereinigte Kurse nebeneinander. Wer `start_date` später setzt, hat genau dieses Problem für die Kerzen davor. Wer es früher setzt, lässt danach einmal `bot backfill` laufen.

Kosten: Die IEX-Historie bei Alpaca beginnt am 27.07.2020. Tageskerzen ab dann sind nur 5 Requests. Stundenkerzen liefert Alpaca nur etwa einen Monat pro Seite, das sind rund 200 Requests pro Jahr Historie bei jedem `bot daily` (gemessen ca. 130 Requests/min, Limit 200/min). Deshalb fragt der Bot Kerzen in Blöcken von höchstens einem Kalenderjahr ab, mit je einem eigenen `fetch_log`-Eintrag. Schlägt ein Block fehl, wird nur dieser wiederholt.

### Inkrementelle Logik

Pro Symbol und Timeframe wird ab der letzten gespeicherten Kerze **minus eine Kerze** geladen. Die Überlappung korrigiert eine Kerze, die beim letzten Lauf noch nicht fertig war. Symbole ohne Daten bekommen automatisch einen Backfill. News werden nie bereinigt und laufen deshalb auch in `bot daily` inkrementell: ab dem Ende des letzten **erfolgreichen** Abrufs dieser Ticker laut `fetch_log`, minus 1 Stunde. Ein fehlgeschlagener Abruf zählt nicht, so entstehen keine Lücken. Symbole ohne eigene News (SPY) werden nicht bei jedem Lauf neu geladen. Gibt es keinen solchen Abruf (neues Symbol, geänderte `news_aliases`), folgt ein Backfill ab `start_date`. Die jüngste gespeicherte News zählt bewusst nicht: Sie kann aus dem Abruf eines anderen Symbols stammen. Duplikate verhindert der Primärschlüssel auf der News-ID.

## Konfiguration

Siehe Kommentare in `config.yaml`. Die wichtigsten Punkte:

- `watchlist`: Einträge mit `role: benchmark` (SPY, QQQ) werden geladen, stehen aber **nicht** in `AppConfig.tradable_symbols`. Strategien dürfen nur diese Liste handeln.
- `news_aliases`: zusätzliche Ticker für die News-Abfrage. Treffer werden dem Watchlist-Symbol zugeordnet. Beispiel: Alpaca führt Alphabet-News unter **GOOG**, nicht GOOGL. Deshalb steht `GOOGL` mit `news_aliases: [GOOG]` in der Watchlist, und die Meldungen landen in `news_symbols` als `GOOGL`.
- `alpaca.feed`: `iex` (gratis) | `delayed_sip` | `sip`. Bei `sip` im Gratis-Plan `data.end_delay_minutes: 16` setzen.
- `alpaca.adjustment`: `raw` | `split` | `dividend` | `all`.
- `alpaca.trading_base_url` / `alpaca.allow_live`: siehe Sicherheit.

## Sicherheit: nur Paper Trading

`bot.broker.safety.create_trading_client()` ist der einzige Weg zu einem Alpaca-`TradingClient`. Aktuell nutzt ihn nur der Marktkalender.

- `https://paper-api.alpaca.markets` → erlaubt
- `https://api.alpaca.markets` → `LiveTradingNotAllowedError`, solange `alpaca.allow_live: false`
- jede andere URL → `EndpointNotAllowedError`

Diese Fehler werden nie still abgefangen, auch nicht vom Kalender-Fallback. Die Regeln sind durch Tests abgesichert.

## Betrieb im Debian-LXC (Proxmox)

Schritt-für-Schritt-Anleitung: **[deploy/DEPLOY.md](deploy/DEPLOY.md)**. Die Einrichtung erledigt das Skript `deploy/setup-debian.sh`:
- Systembenutzer `bot` ohne Login
- Code unter `/opt/trading-bot` (root-eigen)
- uv und Python 3.12 unter `/opt`
- `.env` mit `chmod 600`
- systemd-Units für fetch, daily, backup und check, dazu `bot-notify@.service` für Fehlermeldungen per ntfy
- Wrapper `trading-bot status`

Alle Daten liegen in **`/opt/trading-bot/data`**: die DB plus tägliche konsistente Snapshots in `data/backups/`, erzeugt von `bot backup`. Dieses Verzeichnis sichern.

| Timer | Zeit (America/New_York) | Befehl |
|---|---|---|
| `bot-fetch.timer` | Mo–Fr 09:30, 10:00 … 16:00 | `bot fetch` |
| `bot-daily.timer` | Mo–Fr 17:00 | `bot daily` |
| `bot-backup.timer` | täglich 18:00 | `bot backup --keep 14` |
| `bot-check.timer` | täglich 18:30 | `bot check` (bei Fehler ntfy-Meldung) |

### Timer und Zeitzonen

Die Timer stehen **explizit in `America/New_York`** (`OnCalendar=Mon..Fri *-*-* 09:30:00 America/New_York`), nicht in der lokalen Zeit des Containers. USA und Europa stellen an unterschiedlichen Tagen auf Sommer- bzw. Winterzeit um (USA: 2. Sonntag im März / 1. Sonntag im November; EU: letzter Sonntag im März / Oktober). Mit lokalen Zeiten lägen die Läufe sonst zweimal im Jahr für einige Wochen eine Stunde daneben.

- **Unterstützung:** Zeitzonen-Suffixe in `OnCalendar=` (IANA-Namen wie `America/New_York`) beschreibt `systemd.time(7)` u. a. für systemd 257. Debian 13 „Trixie“ bringt systemd 257 mit, Debian 12 „Bookworm“ systemd 252. Die Funktion gibt es schon deutlich länger (vermutlich seit v235, laut Manpage nicht belegt), also sollten beide passen. Sicherheitshalber im Container prüfen:
  ```bash
  systemctl --version | head -1
  systemd-analyze calendar --iterations=4 'Mon..Fri *-*-* 09:30:00 America/New_York'
  ```
  Die Ausgabe muss die nächsten Läufe in New-York-Zeit und in Lokalzeit zeigen. Eine Fehlermeldung bedeutet: zu altes systemd oder fehlendes `tzdata`.
- **tzdata** muss installiert sein (`/usr/share/zoneinfo/America/New_York`). In minimalen LXC-Templates ggf. `apt install tzdata`.
- **Zeitplan:** `bot-fetch.timer` läuft Mo–Fr 09:30, 10:00 … 15:30, 16:00 New York. `bot-daily.timer` läuft Mo–Fr 17:00 New York und holt verpasste Läufe nach (`Persistent=true`).
- Feiertage und verkürzte Handelstage filtert `bot fetch` über den Alpaca-Kalender. Ist der Kalender nicht erreichbar, gilt als Fallback Mo–Fr 09:30–16:00.

## Entwicklung

```bash
uv run pytest            # Tests (Alpaca wird gemockt, keine Keys nötig)
uv run ruff check . && uv run ruff format --check .
uv run mypy src
```

### Migrationen

Dateien unter `src/bot/storage/sql/sqlite/` mit dem Schema `NNN_name.sql` oder `NNN_name.py`. Eine Python-Migration definiert `upgrade(conn)`, für Datenumwandlungen, die in SQL nicht sauber gehen (z. B. Zeitzonen). Jede Migration läuft atomar in einer Transaktion. Angewendet wird automatisch beim Öffnen der DB oder mit `bot migrate`. Bereits angewendete Migrationen nie ändern, sondern immer eine neue anlegen.

### Später auf Postgres wechseln

1. `storage/postgres.py` mit denselben Methoden wie `SQLiteStorage` (Protocols in `storage/repository.py`). Die Upsert-Syntax `ON CONFLICT … DO UPDATE` ist in Postgres identisch.
2. Migrationen unter `storage/sql/postgres/` ablegen (`trade_date` als `DATE`, im View `ts + interval '1 hour'`).
3. `storage.backend: postgres` in `open_storage()` auswerten.

## Hinweise zu alpaca-py (geprüft gegen v0.45.0)

- Bars und News paginiert das SDK automatisch (`next_page_token`).
- Das SDK wiederholt nur HTTP 429/504, maximal 3× mit festen 3 s Pause. `bot.retry` legt exponentiellen Backoff darüber (auch für 5xx und Verbindungsfehler).
- News werden ohne Volltext (`include_content=False`) geladen. Gespeichert werden Headline, Summary und URL.

## Nächste Schritte

Vorgemerkt, **noch nicht umgesetzt**:

- **Zweite News-Quelle: SEC EDGAR.** Pflichtmeldungen der Watchlist-Unternehmen: 8-K (wesentliche Ereignisse), 10-Q (Quartalsbericht), 10-K (Jahresbericht).
  - Hintergrund: Die Alpaca News API liefert aktuell nur eine Quelle (`fiscal.ai`) mit genau einem Symbol pro Meldung (Stand Testlauf 12/2026).
  - Ideen: Zuordnung über die CIK (Ticker→CIK-Mapping der SEC), eigene Tabelle `filings`, oder Integration in `news` mit `source = 'sec-edgar'`.
  - Rahmenbedingungen: SEC Fair-Access-Regeln beachten (User-Agent mit Kontaktangabe, höchstens 10 Requests/s). ETFs wie SPY/QQQ haben keine 8-K/10-Q/10-K und fallen dabei weg.
