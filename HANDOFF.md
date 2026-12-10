# Handoff

## Stand
- Der Bot läuft seit 06.12.2026 im Debian-12-LXC (Timer fetch/daily/backup aktiv). Am Code wurde in dieser Session nichts geändert.
- Laufzeitprüfung vom 10.12. (Rohausgabe in `testresults.md`): **keine Fehler.**
  - `journalctl -p warning` über 7 Tage: leer.
  - Alle `fetch_log`-Einträge haben Status `ok`: 53 fetch-Läufe (14 pro Handelstag, passt zum Timer), 4 daily-Läufe.
  - Stundenkerzen: an jedem Handelstag alle 25 Symbole, ca. 192–198 Kerzen pro Tag.
  - News kommen täglich an (40–68 an Handelstagen). Tageskerzen gibt es bis zum letzten Handelstag.

## Entscheidungen
Mit dem Nutzer vereinbarte Reihenfolge (weicht bewusst von der alten HANDOFF-Liste „risk → Broker → Strategie“ ab):
1. **Fehler-Benachrichtigung + `bot check`.** Fehlschläge stehen bisher nur im Journal, niemand merkt sie.
2. **Längere Historie:** Tageskerzen auf 5+ Jahre, News deutlich länger als 30 Tage. Begründung: Für Backtests sind 2 Jahre zu wenig Marktphasen. News-Sentiment lässt sich mit 30 Tagen nicht backtesten. Was jetzt geladen wird, wächst danach automatisch weiter.
3. **Strategie-Interface + Backtest-Engine + eine einfache Basis-Strategie** (Momentum/Trendfilter). Erst danach lohnt sich risk/Broker.
4. **`risk/` + Paper-Broker**, dann die beste Strategie im Paper-Trading als Forward-Test.
5. **KI-Agenten** (z. B. News-Sentiment als Feature) zuletzt. Sie müssen die Basis-Strategie im Backtest schlagen.

## Offen / Probleme
- **Konzeptfehler, vor Schritt 2 beheben:** Der Full Refresh der Tageskerzen deckt nur ein *rollierendes* Fenster ab (`daily.backfill_days`). Kerzen, die aus dem Fenster herausfallen, bleiben in der DB, werden aber nicht mehr bereinigt. Bei einem Split liegen dann wieder bereinigte und unbereinigte Kurse gemischt vor. Lösung: ein festes Startdatum (z. B. `data.daily.start_date`), und der Full Refresh lädt immer vom Startdatum bis heute.
- Unbekannt, erst prüfen: Wie weit reichen IEX-Bars und die Alpaca-News-Historie zurück? Wie viele Requests kostet ein News-Backfill über mehrere Jahre (Rate Limit ca. 200/min laut Alpaca, nicht verifiziert)?
- Klein: SPY hat nie News. Deshalb lädt jeder fetch-Lauf für SPY erneut 30 Tage im Modus `backfill` (harmlos, aber unnötig und im Log irreführend).
- Benachrichtigungskanal (ntfy, Telegram, E-Mail …) ist noch **nicht gewählt**, beim Nutzer erfragen.
- IEX-Volumen ist nur der Anteil der IEX-Börse, nicht das Marktvolumen. Für volumenbasierte Signale ungeeignet.

## Nächste Schritte (nächste Session: Schritte 1 + 2)
1. Nutzer nach dem Benachrichtigungskanal fragen, dann **kurz den Plan vorstellen, bevor Code entsteht** (so arbeitet der Nutzer).
2. `bot check`: prüft u. a. Fehler in `fetch_log` der letzten 24 h, ob die letzte Tageskerze zum letzten Handelstag laut `market_calendar` passt, ob es bei geöffnetem Markt heute Stundenkerzen gibt und wann der letzte daily-/backup-Lauf war. Bei Problemen Exit ≠ 0.
3. systemd: Template-Unit `bot-notify@.service`, eingebunden per `OnFailure=` in alle Services. Dazu ein Timer für `bot check` nach dem daily-Job. `setup-debian.sh` und `DEPLOY.md` anpassen.
4. Startdatum-Fix (siehe oben) mit Tests, danach Backfill erweitern. Die Datentiefe vorher per API testen, nicht aus dem Gedächtnis annehmen.
5. Rollout: `git push`, im Container vorher `pct snapshot`, dann `git pull --ff-only && bash deploy/setup-debian.sh`, danach einmalig den erweiterten Backfill.
