# broker/

- `base.py` – abstraktes `Broker`-Interface (`get_price`, `get_positions`, `place_order`, `get_account`). **Noch nicht implementiert.**
- `safety.py` – Paper-only-Sperre. `create_trading_client()` ist der einzige erlaubte Weg zu einem Alpaca-`TradingClient`:
  - `https://paper-api.alpaca.markets` → erlaubt
  - `https://api.alpaca.markets` → `LiveTradingNotAllowedError`, solange `alpaca.allow_live: false`
  - jede andere URL → `EndpointNotAllowedError`

Eine spätere Implementierung (z. B. `alpaca_paper.py`) erbt von `Broker` und lässt jede Order vorher durch `risk/` prüfen.
