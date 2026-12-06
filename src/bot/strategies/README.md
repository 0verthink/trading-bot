# strategies/ (noch nicht implementiert)

Hier entstehen später Strategien, die aus den gespeicherten Daten (`BarRepository`, `NewsRepository`) Signale erzeugen.

Regeln:
- Strategien lesen nur über die Repository-Interfaces, nie direkt aus SQLite.
- Gehandelt werden dürfen nur `AppConfig.tradable_symbols`. Benchmarks (`role: benchmark`, z. B. SPY/QQQ) dienen nur als Vergleichsgröße.
- Strategien erzeugen Signale, keine Orders. Orders entstehen erst nach Prüfung durch `risk/`.
