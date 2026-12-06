"""Persistenz. Zugriff ausschließlich über die Protokolle in `repository.py`."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from bot.config import StorageConfig
from bot.storage.repository import Storage, UpsertResult
from bot.storage.sqlite import SQLiteStorage
from bot.timeutil import MARKET_TZ

__all__ = ["SQLiteStorage", "Storage", "UpsertResult", "open_storage"]


def open_storage(cfg: StorageConfig, market_tz: ZoneInfo | None = None) -> SQLiteStorage:
    """Factory: hier kommt später die Auswahl für Postgres hinzu."""
    if cfg.backend == "sqlite":
        return SQLiteStorage.open(cfg.sqlite_path, market_tz or MARKET_TZ)
    raise ValueError(f"Unbekanntes Storage-Backend: {cfg.backend}")  # pragma: no cover
