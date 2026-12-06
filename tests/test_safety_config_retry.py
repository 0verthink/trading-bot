from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import requests
from alpaca.common.exceptions import APIError

from bot.broker.base import Broker
from bot.broker.safety import (
    LIVE_URL,
    PAPER_URL,
    EndpointNotAllowedError,
    LiveTradingNotAllowedError,
    assert_endpoint_allowed,
    create_trading_client,
)
from bot.config import AlpacaConfig, ConfigError, RetryConfig, Secrets, load_config
from bot.data.market_calendar import TradingSession, WeekdayCalendar, is_market_open
from bot.retry import call_with_retry
from tests.conftest import make_config

NY = ZoneInfo("America/New_York")
SECRETS = Secrets(api_key="k", secret_key="s")

# ---------------------------------------------------------------------- safety


def test_paper_endpoint_allowed() -> None:
    assert assert_endpoint_allowed(PAPER_URL, allow_live=False) is True
    assert assert_endpoint_allowed(PAPER_URL + "/", allow_live=False) is True


def test_live_endpoint_blocked_without_flag() -> None:
    with pytest.raises(LiveTradingNotAllowedError):
        assert_endpoint_allowed(LIVE_URL, allow_live=False)
    with pytest.raises(LiveTradingNotAllowedError):
        assert_endpoint_allowed("HTTPS://API.ALPACA.MARKETS/", allow_live=False)


def test_live_endpoint_allowed_only_with_flag() -> None:
    assert assert_endpoint_allowed(LIVE_URL, allow_live=True) is False


def test_unknown_endpoint_always_blocked() -> None:
    with pytest.raises(EndpointNotAllowedError):
        assert_endpoint_allowed("https://evil.example.com", allow_live=True)


def test_create_trading_client_blocks_live() -> None:
    cfg = AlpacaConfig(trading_base_url=LIVE_URL, allow_live=False)
    with pytest.raises(LiveTradingNotAllowedError):
        create_trading_client(cfg, SECRETS)


def test_create_trading_client_uses_paper() -> None:
    client = create_trading_client(AlpacaConfig(), SECRETS)
    assert str(client._base_url).rstrip("/") == PAPER_URL


def test_broker_interface_is_abstract() -> None:
    with pytest.raises(TypeError):
        Broker()  # type: ignore[abstract]
    assert Broker.__abstractmethods__ == {
        "get_price",
        "get_positions",
        "place_order",
        "get_account",
    }


# ---------------------------------------------------------------------- config


def test_benchmarks_are_not_tradable() -> None:
    config = make_config()
    assert config.all_symbols == ["AAPL", "MSFT", "SPY"]
    assert config.tradable_symbols == ["AAPL", "MSFT"]
    assert config.benchmark_symbols == ["SPY"]


def test_duplicate_symbols_rejected() -> None:
    with pytest.raises(ValueError, match="doppelt"):
        make_config(watchlist=[{"symbol": "aapl"}, {"symbol": "AAPL"}])


def test_repo_config_is_valid() -> None:
    config = load_config(Path(__file__).parent.parent / "config.yaml")
    assert len(config.all_symbols) == 25
    assert set(config.benchmark_symbols) == {"SPY", "QQQ"}
    assert config.alpaca.feed == "iex"
    assert config.alpaca.allow_live is False
    assert config.storage.sqlite_path.is_absolute()


def test_invalid_config_raises(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text("watchlist: []\n")
    with pytest.raises(ConfigError):
        load_config(path)


# ----------------------------------------------------------------------- retry


def _api_error(status: int) -> APIError:
    response = requests.Response()
    response.status_code = status
    return APIError("boom", requests.HTTPError(response=response))


def test_retry_on_rate_limit_then_success() -> None:
    calls = {"n": 0}
    sleeps: list[float] = []

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise _api_error(429)
        return "ok"

    cfg = RetryConfig(attempts=5, base_delay_seconds=1, max_delay_seconds=10)
    assert call_with_retry(flaky, cfg, sleep=sleeps.append) == "ok"
    assert calls["n"] == 3
    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0]  # exponentiell


def test_no_retry_on_auth_error() -> None:
    calls = {"n": 0}

    def unauthorized() -> None:
        calls["n"] += 1
        raise _api_error(401)

    with pytest.raises(APIError):
        call_with_retry(unauthorized, RetryConfig(attempts=5), sleep=lambda _: None)
    assert calls["n"] == 1


def test_retry_gives_up_after_attempts() -> None:
    def down() -> None:
        raise requests.ConnectionError("down")

    with pytest.raises(requests.ConnectionError):
        call_with_retry(down, RetryConfig(attempts=3), sleep=lambda _: None)


# -------------------------------------------------------------------- calendar


class HolidayCalendar:
    def session(self, day: date) -> TradingSession | None:
        if day == date(2026, 12, 25):
            return None
        if day == date(2026, 11, 27):  # Tag nach Thanksgiving: Schluss 13:00
            return TradingSession(
                day, datetime(2026, 11, 27, 9, 30, tzinfo=NY), datetime(2026, 11, 27, 13, tzinfo=NY)
            )
        return WeekdayCalendar(NY).session(day)


@pytest.mark.parametrize(
    ("utc_time", "expected"),
    [
        (datetime(2026, 12, 4, 15, 0, tzinfo=UTC), True),  # Fr 10:00 ET (Winterzeit)
        (datetime(2026, 12, 4, 14, 0, tzinfo=UTC), False),  # Fr 09:00 ET, vor Eröffnung
        (datetime(2026, 12, 4, 21, 10, tzinfo=UTC), True),  # 16:10 ET, in Kulanzzeit
        (datetime(2026, 12, 4, 21, 20, tzinfo=UTC), False),  # 16:20 ET
        (datetime(2026, 12, 5, 15, 0, tzinfo=UTC), False),  # Samstag
        (datetime(2026, 12, 25, 15, 0, tzinfo=UTC), False),  # Weihnachten
        (datetime(2026, 11, 27, 18, 30, tzinfo=UTC), False),  # 13:30 ET, verkürzter Tag
        (datetime(2026, 7, 1, 13, 45, tzinfo=UTC), True),  # 09:45 ET (Sommerzeit, UTC-4)
    ],
)
def test_is_market_open(utc_time: datetime, expected: bool) -> None:
    grace = timedelta(minutes=15)
    assert is_market_open(HolidayCalendar(), utc_time, NY, grace) is expected


def test_placeholder_keys_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.config import load_secrets

    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text(
        (Path(__file__).parent.parent / ".env.example").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Platzhalter"):
        load_secrets(env)
