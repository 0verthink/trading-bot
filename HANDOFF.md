# Handoff

## Stand
Schritte 1 und 2 der Gesamtreihenfolge sind **fertig, gepusht und im Container ausgerollt** (13.12.2026). `trading-bot check` meldet „Alle Prüfungen bestanden“.
- **ntfy-Benachrichtigung** (`17ce825`): `src/bot/notify.py`, `bot notify`, `bot-notify@.service`; `OnFailure=` in allen Diensten.
- **`bot check`** (`58abcca`): `src/bot/health.py`, `bot-check.service/.timer` täglich 18:30 New York. Prüft:
  - `fetch_log`: Fehler oder hängende Läufe in den letzten 24 h
  - Tageskerzen bis zum letzten abgeschlossenen Handelstag
  - Stundenkerzen von heute
  - letzter erfolgreicher `daily` nach Börsenschluss
  - Sicherung jünger als 26 h
  - Kalender mindestens 30 Tage im Voraus
- **Festes Startdatum** (`3347ffa`): `data.{daily,hourly,news}.start_date` ersetzt `backfill_days` (alte Configs werden mit Hinweis abgelehnt). `daily` macht Full Refresh für Tages- **und** Stundenkerzen ab `start_date`. News laufen inkrementell ab `range_end` des letzten erfolgreichen Abrufs genau dieser Ticker (`fetch_log`). Migration 004 legt dafür einen Index an.
- **Lange Historie** (`90c4bb7`): Kerzen ab 2020-07-27, News ab 2026-04-01. Kerzen werden in Jahresblöcken (UTC) abgefragt, je Block ein `fetch_log`-Eintrag.
- **Bestand im Container:** 40 088 Tageskerzen und 291 548 Stundenkerzen (25 Symbole, ab 2020-07-27, keine `unknown`-Session), 9 412 News ab 2026-04-29, Kalender 2020-07-27 bis 2027-12-13.
- Tests: 133 grün, ruff und mypy sauber.

## Entscheidungen
- ntfy.sh mit Zufalls-Topic, kein Token, kein Totmannschalter. `bot check` meldet nur über Exit 1 → OnFailure.
- `backfill_days` **komplett entfernt** (statt nur bei full_refresh verboten): Ein rollierendes Fenster wird bei Tagesdaten nie gebraucht.
- Stundenkerzen ebenfalls Full Refresh, mit voller Tiefe (Nutzerentscheidung, damit der Bärenmarkt 2022 enthalten ist). Kosten bewusst akzeptiert: ~1200 Requests ≈ 9–10 Min. pro `daily`, plus ~200 pro Jahr. Die Variante über die Corporate-Actions-API (nur betroffene Symbole) bleibt eine spätere Option.
- News-Basis ist nur der eigene erfolgreiche Abruf. Der frühere Fallback „jüngste News“ wurde entfernt, weil ein Symbol sonst als geladen galt, sobald die News eines anderen Symbols es mit verschlagwortete.
- News ab 2026-04-01: Alles Verfügbare sichern, falls Alpaca rollierend löscht.

## Offen / Probleme
- **API-Fakten (geprüft 13.12.):**
  - IEX-Kerzen gibt es erst ab 2020-07-27 (SPY-Tageskerzen ab 11/2018).
  - Stundenkerzen kommen nur mit ~1 Monat pro Seite.
  - Rate Limit 200/min, gemessen ~130 Requests/min sequenziell.
- **News-Historie nur ab 2026-04-29.** Ob das Archiv rollierend ist, ist unklar. In ein paar Tagen erneut prüfen, ob sich der Beginn verschiebt:
  `GET https://data.alpaca.markets/v1beta1/news?symbols=AAPL&start=2000-01-01T00:00:00Z&sort=asc&limit=1`
  (Das Prüfskript lag im Scratchpad und ist evtl. weg.)
- **Für Sentiment-Backtests wichtig:**
  - Jede Alpaca-News hat genau **ein** Symbol (`news_symbols` = `news`).
  - Es gibt nur ~7,5 Monate History.
  - SPY hat nie News.
- Den ersten regulären `daily` (Mo 17:00 New York) mit Full Refresh über 6 Jahre beobachten: Dauer (`journalctl -u bot-daily`) und mögliche 429-Fehler. Das Zeitlimit der Unit liegt bei 30 Min.
- `start_date` später setzen: Ältere Daten bleiben in der DB, werden aber nicht mehr bereinigt (in config.yaml und README dokumentiert, nicht technisch verhindert).
- Ein einzelner fehlgeschlagener fetch-Lauf wird zweimal gemeldet: sofort und abends von `bot check`. Das ist gewollt.
- IEX-Volumen ist nur der IEX-Anteil, für Volumensignale ungeeignet.

## Nächste Schritte
1. Montag: ersten regulären `daily` und den `bot-check` um 18:30 kontrollieren. Snapshots `vor-check` und `vor-historie` danach löschen (`pct delsnapshot 120 …`).
2. In ein paar Tagen: News-Beginn erneut prüfen (siehe oben).
3. **Schritt 3 der Gesamtreihenfolge: Strategie-Interface + Backtest-Engine + einfache Basis-Strategie** (Momentum/Trendfilter auf Tageskerzen). Zuerst dem Nutzer einen kurzen Plan mit Ordnerstruktur vorstellen. Verbindliche Regeln stehen in `src/bot/strategies/README.md`: Strategien lesen nur über Repository-Protocols und erzeugen Signale, keine Orders. Für den Backtest zu klären:
   - Datenzugriff über `trade_date` / `bars_with_session`
   - Kosten und Slippage
   - kein Look-ahead (Signal am Schluss, Ausführung frühestens zur nächsten Eröffnung)
   - SPY als Benchmark
4. Danach `risk/` + Paper-Broker, zuletzt KI-Agenten (müssen die Basis-Strategie im Backtest schlagen).
