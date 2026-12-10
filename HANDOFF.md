# Handoff

## Stand
- **Commit 1 erledigt, gepusht (`17ce825`) und im Container eingerichtet:** Fehlermeldungen per ntfy. Laut Nutzer hat alles geklappt (Probenachricht, `bot-notify@test.service`, OnFailure-Zeilen).
  - `src/bot/notify.py`: Nachricht bauen (MONITOR_*-Variablen von systemd, Journal-Zeilen genau des fehlgeschlagenen Laufs über `MONITOR_INVOCATION_ID`, gekürzt auf < 3800 Byte von vorn), Versand per urllib als JSON-Publish, 3 Versuche bei Netzwerkfehler/5xx/429, kein Retry bei 4xx.
  - `cli.py`: `bot notify <unit>` und `bot notify --test`. Läuft **vor** `load_config` (Dispatch in `_dispatch`), damit auch Config-Fehler gemeldet werden.
  - `config.py`: `NtfySettings` + `load_ntfy_settings` (`NTFY_URL` = Server + Topic, optional `NTFY_TOKEN`).
  - `deploy/systemd/bot-notify@.service` (mit `SupplementaryGroups=systemd-journal`, ohne eigenes OnFailure); `OnFailure=bot-notify@%n.service` in fetch, daily, backup.
  - `setup-debian.sh` warnt, wenn NTFY_URL fehlt. DEPLOY.md hat den neuen Abschnitt 5 (Einrichtung ntfy). README, CLAUDE.md und `.env.example` sind ergänzt.
  - Tests: `tests/test_notify.py` (98 Tests gesamt grün, ruff + mypy sauber).

## Entscheidungen
- **Kanal ntfy** über das öffentliche ntfy.sh mit langem Zufalls-Topic, **ohne Token** (nur für einen eigenen Server oder ein reserviertes Topic nötig).
- **Kein Totmannschalter** (healthchecks.io) vorerst. Ist der Container aus oder ohne Netz, kommt keine Meldung. Später nachrüstbar.
- Keine Sperre gegen wiederholte Meldungen: Bei einem dauerhaften fetch-Fehler kommt alle 30 Min. eine Meldung. Bewusst so gelassen.
- **Ein Benachrichtigungsweg:** `bot check` meldet nicht selbst. Es endet mit Exit 1, und `OnFailure` löst die Meldung aus.
- **Vom Nutzer freigegebener Plan** für die nächsten Commits (siehe unten), inkl.:
  - **Stundenkerzen bekommen ebenfalls `start_date` + Full Refresh in `daily`.** Grund: Mit `adjustment: all` bereinigt Alpaca auch Stundenkerzen bei Splits rückwirkend. Inkrementell lägen sonst gemischte Kurse vor. Die gezieltere Variante über die Corporate-Actions-API ist auf später verschoben.
  - SPY-News-Fix mit einbauen.
- Gesamtreihenfolge unverändert: Benachrichtigung/Check → längere Historie → Strategie-Interface + Backtest → risk/Paper-Broker → KI-Agenten.

## Offen / Probleme
- **Konzeptfehler (noch nicht behoben):** Der Full Refresh der Tageskerzen läuft über ein rollierendes Fenster (`daily.backfill_days`). Kerzen, die herausfallen, werden nicht mehr bereinigt. Gleiches Problem hat die inkrementelle Logik der Stundenkerzen bei Splits.
- Unbekannt, erst per API prüfen: wie weit IEX-Bars (Tag/Stunde) und die News-Historie zurückreichen, Requests pro Jahr News-Backfill, tatsächliches Rate Limit (Header).
- Das Zeitfenster der Stundenhistorie ist noch nicht festgelegt. Mit dem Nutzer klären, sobald die Probe-Ergebnisse da sind.
- SPY hat nie News. Deshalb lädt jeder fetch-Lauf 30 Tage im Modus `backfill` neu.
- Journal-Zeilen in der ntfy-Meldung sind erst beim ersten echten Fehlschlag verifiziert. Prüfbefehl siehe DEPLOY.md bzw.: `runuser -u bot -g bot -G systemd-journal -- journalctl -u bot-daily -n 3`.
- IEX-Volumen ist nur der IEX-Anteil, für Volumensignale ungeeignet.

## Nächste Schritte
1. **Commit 2: `bot check`.** Ausgabe zeilenweise OK/FEHLER, Exit 1 bei Fehler. Uhr injiziert, Tests mit `NOW`. Prüfungen:
   - `fetch_log` der letzten 24 h: Einträge mit `error` oder `running` älter als 1 h
   - letzte Tageskerze jedes Symbols = letzter abgeschlossener Handelstag laut `market_calendar`
   - an Handelstagen Stundenkerzen von heute für alle Symbole (erst ab ausreichend Abstand zur Eröffnung)
   - letzter erfolgreicher `daily` passt zum letzten Handelstag, neueste Sicherung jünger als 26 h
   - `market_calendar` reicht ≥ 30 Tage in die Zukunft

   Dazu `bot-check.service` (mit OnFailure) + `bot-check.timer` täglich 18:30 America/New_York, **auch am Wochenende**. `setup-debian.sh` (TIMERS-Array), DEPLOY.md, README anpassen.
2. **Commit 3: festes Startdatum.** `TimeframeConfig.start_date`; Validator: bei `full_refresh: true` ist `start_date` Pflicht und `backfill_days` verboten. `plan_bar_requests`, Backfill neuer Symbole und `sync_calendar` rechnen ab dem Startdatum. Stundenkerzen bekommen Full Refresh in `daily`. News bekommen `start_date`, bleiben aber inkrementell. SPY-News-Fix: Basis ist der letzte erfolgreiche News-Abruf aus `fetch_log`. Tests dazu.
3. **Datentiefe prüfen:** Probe-Skript im Scratchpad (nicht im Repo) mit den Paper-Keys: früheste Tages-/Stundenkerze (AAPL, SPY), früheste News, Requests pro Jahr, Rate-Limit-Header. Danach Startdaten in `config.yaml` mit dem Nutzer festlegen.
4. **Rollout:** push, im Container zuerst `pct snapshot`, dann `git pull --ff-only && bash deploy/setup-debian.sh`, danach einmal `trading-bot backfill`. Danach `bot check` von Hand laufen lassen.
