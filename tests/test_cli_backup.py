from __future__ import annotations

import sqlite3
from pathlib import Path

from bot.cli import main
from bot.models import Timeframe
from bot.storage.sqlite import SQLiteStorage
from tests.conftest import days_ago, make_bar


def _write_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "storage:\n  sqlite_path: data/bot.db\nlogging:\n  dir: logs\n"
        "watchlist:\n  - symbol: AAPL\n",
        encoding="utf-8",
    )
    return cfg


def test_backup_creates_consistent_copy_and_rotates(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    storage = SQLiteStorage.open(tmp_path / "data" / "bot.db")
    storage.upsert_bars(
        [make_bar("AAPL", days_ago(i)) for i in range(3)], feed="iex", adjustment="all"
    )
    storage.close()

    backup_dir = tmp_path / "data" / "backups"
    for i in range(3):
        (backup_dir).mkdir(parents=True, exist_ok=True)
        (backup_dir / f"bot-2020010{i + 1}T000000Z.db").write_bytes(b"alt")

    assert main(["--config", str(cfg), "backup", "--keep", "2"]) == 0

    backups = sorted(backup_dir.glob("bot-*.db"))
    assert len(backups) == 2  # neueste alte + neue Sicherung
    newest = backups[-1]
    conn = sqlite3.connect(newest)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM bars WHERE timeframe = ?", (str(Timeframe.DAY),)
        ).fetchone()[0]
        == 3
    )
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 3
    assert not list(backup_dir.glob("*.tmp"))
