"""Logging nach stdout (systemd-Journal) und in eine rotierende Datei. Zeiten in UTC."""

from __future__ import annotations

import logging
import sys
import time
from logging.handlers import RotatingFileHandler

from bot.config import LoggingConfig

FORMAT = "%(asctime)sZ %(levelname)-7s %(name)s: %(message)s"
DATEFMT = "%Y-%m-%dT%H:%M:%S"


def setup_logging(cfg: LoggingConfig) -> None:
    formatter = logging.Formatter(FORMAT, DATEFMT)
    formatter.converter = time.gmtime

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(cfg.level.upper())

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    root.addHandler(stream)

    cfg.dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        cfg.dir / "bot.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    # Bibliotheken leiser stellen
    for noisy in ("urllib3", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
