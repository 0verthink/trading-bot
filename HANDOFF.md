# Handoff

## Stand
- `CLAUDE.md` neu angelegt: Befehle (uv, pytest, ruff, mypy, `bot`-CLI), Datenfluss, nicht offensichtliche Projektregeln (UTC/`trade_date`, Full Refresh der Tageskerzen, Marktkalender, Benchmarks/`news_aliases`, Paper-only-Sperre, Storage-Protocols, Migrationen), Test-Helfer und Deployment.
- `CLAUDE.md` weist an, zu Beginn jeder Session `HANDOFF.md` zu lesen.
- `.claude/commands/handoff.md` (Befehl `/handoff`) ist jetzt im Repo.
- Am Code selbst wurde nichts geändert.

## Entscheidungen
- `CLAUDE.md` ist auf Deutsch, passend zu Code, README und Commits.
- `CLAUDE.md` wiederholt das README nicht, sondern hält nur die Regeln fest, die man sonst erst beim Lesen mehrerer Dateien erkennt. Details stehen weiter in `README.md`, `deploy/DEPLOY.md` und den README-Dateien der Platzhalter-Module.

## Offen / Probleme
- Keine bekannten Bugs.
- `strategies/`, `agents/`, `risk/` und `broker/base.py` sind weiterhin nur Platzhalter. Die Regeln dafür stehen in den jeweiligen README-Dateien.

## Nächste Schritte
Konkrete Prioritäten sind noch nicht festgelegt, beim Nutzer erfragen. Naheliegende Reihenfolge laut den Modul-README-Dateien:
1. `risk/` mit den Prüfungen aus `src/bot/risk/README.md`.
2. Paper-Broker als Implementierung von `broker/base.py:Broker` (über `create_trading_client`, jede Order durch `risk/`).
3. Erste Strategie auf Basis der Repository-Protocols, die Signale statt Orders erzeugt.
