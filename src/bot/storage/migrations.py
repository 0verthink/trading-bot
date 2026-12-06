"""Minimaler Migrations-Runner: versionierte Dateien `NNN_name.sql` oder `NNN_name.py`.

SQL-Dateien werden als Skript ausgeführt. Python-Migrationen (für Datenumwandlungen, die in
SQL nicht sauber gehen, z. B. Zeitzonen) definieren `upgrade(conn: sqlite3.Connection)`.

Bereits angewendete Versionen stehen in `schema_version`. Jede Migration läuft in einer
eigenen Transaktion. Für einen späteren Postgres-Wechsel bekommt jedes Backend ein eigenes
Unterverzeichnis (storage/sql/sqlite, storage/sql/postgres).
"""

from __future__ import annotations

import importlib.util
import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable

from bot.timeutil import to_db, utcnow

log = logging.getLogger(__name__)

_NAME_RE = re.compile(r"^(\d{3})_([a-z0-9_]+)\.(sql|py)$")

Upgrade = Callable[[sqlite3.Connection], None]


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str | None = None
    upgrade: Upgrade | None = None


def _load_python(entry: Traversable, name: str) -> Upgrade:
    with resources.as_file(entry) as path:
        spec = importlib.util.spec_from_file_location(f"bot_migration_{name}", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Migration {entry.name} nicht ladbar")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    upgrade: Upgrade | None = getattr(module, "upgrade", None)
    if upgrade is None:
        raise RuntimeError(f"Migration {entry.name} hat keine Funktion upgrade(conn)")
    return upgrade


def discover(backend: str = "sqlite") -> list[Migration]:
    folder = resources.files("bot.storage") / "sql" / backend
    migrations = []
    for entry in folder.iterdir():
        match = _NAME_RE.match(entry.name)
        if not match:
            continue
        version, name, ext = int(match.group(1)), match.group(2), match.group(3)
        if ext == "sql":
            migrations.append(Migration(version, name, sql=entry.read_text(encoding="utf-8")))
        else:
            migrations.append(Migration(version, name, upgrade=_load_python(entry, name)))
    migrations.sort(key=lambda m: m.version)
    versions = [m.version for m in migrations]
    if len(versions) != len(set(versions)):
        raise RuntimeError(f"Doppelte Migrationsversionen: {versions}")
    return migrations


def applied_versions(conn: sqlite3.Connection) -> set[int]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        " version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    conn.commit()
    return {row[0] for row in conn.execute("SELECT version FROM schema_version")}


def migrate(conn: sqlite3.Connection, migrations: list[Migration] | None = None) -> list[int]:
    """Wendet alle ausstehenden Migrationen an und gibt deren Versionen zurück."""
    migrations = migrations if migrations is not None else discover("sqlite")
    done = applied_versions(conn)
    applied: list[int] = []
    for m in migrations:
        if m.version in done:
            continue
        log.info("Wende Migration %03d_%s an", m.version, m.name)
        record = (
            "INSERT INTO schema_version (version, name, applied_at) "
            f"VALUES ({m.version}, '{m.name}', '{to_db(utcnow())}')"
        )
        try:
            if m.sql is not None:
                # executescript committet vorher implizit; BEGIN/COMMIT klammern atomar.
                conn.executescript(f"BEGIN;\n{m.sql}\n;{record};\nCOMMIT;")
            else:
                assert m.upgrade is not None
                conn.execute("BEGIN")
                m.upgrade(conn)
                conn.execute(record)
                conn.commit()
        except Exception:
            conn.rollback()
            raise
        applied.append(m.version)
    return applied
