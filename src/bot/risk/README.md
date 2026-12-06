# risk/ (noch nicht implementiert)

Letzte Instanz vor jeder Order. Geplante Prüfungen:
- Symbol ist in `tradable_symbols` (keine Benchmarks)
- maximale Positionsgröße, maximales Gesamtexposure, Tagesverlust-Limit
- keine Orders außerhalb der Handelszeit
- Broker-Client stammt aus `broker.safety.create_trading_client` (Paper-only)
