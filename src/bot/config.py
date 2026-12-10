"""Konfiguration aus config.yaml (Struktur) und .env (Secrets)."""

from __future__ import annotations

import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DEFAULT_CONFIG_PATH = Path("config.yaml")
PLACEHOLDER_PREFIX = "your-paper"  # Werte aus .env.example


class ConfigError(RuntimeError):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SymbolRole(StrEnum):
    TRADABLE = "tradable"
    BENCHMARK = "benchmark"


class WatchlistEntry(_Strict):
    symbol: str
    role: SymbolRole = SymbolRole.TRADABLE
    # Weitere Ticker, unter denen die News API Meldungen zu diesem Wert führt (z. B. GOOGL -> GOOG).
    # Gefundene Meldungen werden dem Watchlist-Symbol zugeordnet.
    news_aliases: list[str] = Field(default_factory=list)

    @field_validator("symbol")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("news_aliases")
    @classmethod
    def _upper_aliases(cls, v: list[str]) -> list[str]:
        return [a.strip().upper() for a in v]


class AlpacaConfig(_Strict):
    feed: Literal["iex", "sip", "delayed_sip"] = "iex"
    adjustment: Literal["raw", "split", "dividend", "all"] = "all"
    trading_base_url: str = "https://paper-api.alpaca.markets"
    allow_live: bool = False


class MarketConfig(_Strict):
    timezone: str = "America/New_York"
    close_grace_minutes: int = Field(default=15, ge=0)
    use_alpaca_calendar: bool = True
    # Kalender wird für das Backfill-Fenster plus so viele Tage in die Zukunft gespeichert.
    calendar_days_ahead: int = Field(default=365, ge=7)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


class TimeframeConfig(_Strict):
    backfill_days: int = Field(gt=0)
    full_refresh: bool = False


class NewsConfig(_Strict):
    backfill_days: int = Field(default=30, gt=0)


class DataConfig(_Strict):
    daily: TimeframeConfig = TimeframeConfig(backfill_days=730, full_refresh=True)
    hourly: TimeframeConfig = TimeframeConfig(backfill_days=30, full_refresh=False)
    news: NewsConfig = NewsConfig()
    bars_batch_size: int = Field(default=25, gt=0)
    end_delay_minutes: int = Field(default=0, ge=0)


class StorageConfig(_Strict):
    backend: Literal["sqlite"] = "sqlite"
    sqlite_path: Path = Path("data/bot.db")


class LoggingConfig(_Strict):
    dir: Path = Path("logs")
    level: str = "INFO"


class RetryConfig(_Strict):
    attempts: int = Field(default=5, ge=1)
    base_delay_seconds: float = Field(default=5, ge=0)
    max_delay_seconds: float = Field(default=60, ge=0)


class AppConfig(_Strict):
    alpaca: AlpacaConfig = AlpacaConfig()
    market: MarketConfig = MarketConfig()
    data: DataConfig = DataConfig()
    storage: StorageConfig = StorageConfig()
    logging: LoggingConfig = LoggingConfig()
    retry: RetryConfig = RetryConfig()
    watchlist: list[WatchlistEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_symbols(self) -> AppConfig:
        seen: set[str] = set()
        for entry in self.watchlist:
            if entry.symbol in seen:
                raise ValueError(f"Symbol doppelt in der Watchlist: {entry.symbol}")
            seen.add(entry.symbol)
        aliases: set[str] = set()
        for entry in self.watchlist:
            for alias in entry.news_aliases:
                if alias in seen:
                    raise ValueError(
                        f"News-Alias {alias} von {entry.symbol} ist selbst in der Watchlist"
                    )
                if alias in aliases:
                    raise ValueError(f"News-Alias {alias} mehrfach vergeben")
                aliases.add(alias)
        return self

    @property
    def all_symbols(self) -> list[str]:
        """Alle Symbole, für die Daten geladen werden (inkl. Benchmarks)."""
        return [e.symbol for e in self.watchlist]

    @property
    def tradable_symbols(self) -> list[str]:
        """Nur diese Symbole dürfen Strategien später handeln."""
        return [e.symbol for e in self.watchlist if e.role is SymbolRole.TRADABLE]

    @property
    def news_alias_map(self) -> dict[str, str]:
        """Alias -> Watchlist-Symbol, z. B. {"GOOG": "GOOGL"}."""
        return {a: e.symbol for e in self.watchlist for a in e.news_aliases}

    def news_query_symbols(self, symbol: str) -> list[str]:
        """Ticker, die für die News eines Watchlist-Symbols abgefragt werden."""
        for e in self.watchlist:
            if e.symbol == symbol:
                return [symbol, *e.news_aliases]
        return [symbol]

    @property
    def benchmark_symbols(self) -> list[str]:
        return [e.symbol for e in self.watchlist if e.role is SymbolRole.BENCHMARK]

    def resolve_paths(self, base_dir: Path) -> AppConfig:
        """Relative Pfade relativ zum Config-Verzeichnis auflösen."""

        def _abs(p: Path) -> Path:
            return p if p.is_absolute() else (base_dir / p).resolve()

        return self.model_copy(
            update={
                "storage": self.storage.model_copy(
                    update={"sqlite_path": _abs(self.storage.sqlite_path)}
                ),
                "logging": self.logging.model_copy(update={"dir": _abs(self.logging.dir)}),
            }
        )


class Secrets(_Strict):
    api_key: str
    secret_key: str


class NtfySettings(_Strict):
    """Ziel für Fehlermeldungen: ntfy-Server und Topic (aus NTFY_URL), optional Access-Token."""

    server: str
    topic: str
    token: str | None = None


_NTFY_TOPIC = re.compile(r"^[-_A-Za-z0-9]{1,64}$")


def load_ntfy_settings(env_file: Path | None = None) -> NtfySettings:
    """Liest NTFY_URL (z. B. https://ntfy.sh/mein-topic) und optional NTFY_TOKEN."""
    load_dotenv(env_file, override=False)
    url = os.environ.get("NTFY_URL", "").strip()
    token = os.environ.get("NTFY_TOKEN", "").strip() or None
    if not url:
        raise ConfigError("NTFY_URL fehlt in .env – ohne sie kann keine Fehlermeldung raus.")
    parsed = urlsplit(url)
    server_path, _, topic = parsed.path.rstrip("/").rpartition("/")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError(f"NTFY_URL muss mit http:// oder https:// beginnen: {url}")
    if parsed.query or parsed.fragment or not _NTFY_TOPIC.match(topic):
        raise ConfigError(f"NTFY_URL braucht die Form https://<server>/<topic>: {url}")
    return NtfySettings(
        server=f"{parsed.scheme}://{parsed.netloc}{server_path}", topic=topic, token=token
    )


def load_config(path: Path | None = None) -> AppConfig:
    path = path or Path(os.environ.get("BOT_CONFIG", DEFAULT_CONFIG_PATH))
    if not path.is_file():
        raise ConfigError(f"Config-Datei nicht gefunden: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        config = AppConfig.model_validate(raw)
    except ValueError as exc:
        raise ConfigError(f"Ungültige Config {path}:\n{exc}") from exc
    return config.resolve_paths(path.resolve().parent)


def load_secrets(env_file: Path | None = None) -> Secrets:
    """Liest ALPACA_API_KEY/ALPACA_SECRET_KEY aus .env bzw. der Umgebung."""
    load_dotenv(env_file, override=False)
    key = os.environ.get("ALPACA_API_KEY", "").strip()
    secret = os.environ.get("ALPACA_SECRET_KEY", "").strip()
    if not key or not secret:
        raise ConfigError(
            "ALPACA_API_KEY und ALPACA_SECRET_KEY fehlen. "
            ".env.example nach .env kopieren und Paper-Keys eintragen."
        )
    if PLACEHOLDER_PREFIX in key or PLACEHOLDER_PREFIX in secret:
        raise ConfigError(
            "In .env stehen noch die Platzhalter aus .env.example. "
            "Bitte echte Paper-Keys eintragen."
        )
    return Secrets(api_key=key, secret_key=secret)
