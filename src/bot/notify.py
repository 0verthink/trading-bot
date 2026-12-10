"""Fehlermeldungen per ntfy.

Aufgerufen von der systemd-Template-Unit `bot-notify@.service`, die per `OnFailure=` an allen
Bot-Diensten hängt. systemd (ab v251) übergibt dabei MONITOR_*-Variablen mit Ergebnis und
Invocation-ID des fehlgeschlagenen Laufs; damit werden genau dessen Journal-Zeilen mitgeschickt.

Versand bewusst per urllib statt requests/alpaca-py, und `bot notify` lädt keine config.yaml:
Die Meldung soll auch dann rausgehen, wenn die Konfiguration kaputt ist.
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from bot.config import NtfySettings

log = logging.getLogger(__name__)

# ntfy nimmt Nachrichten bis 4096 Byte an, längere werden zum Anhang. Reserve für den Kopf.
MAX_MESSAGE_BYTES = 3800
MAX_LINE_CHARS = 300
JOURNAL_LINES = 20
RETRYABLE_HTTP = {408, 425, 429, 500, 502, 503, 504}


class NotifyError(RuntimeError):
    pass


@dataclass(frozen=True)
class FailureInfo:
    """Was systemd über den fehlgeschlagenen Lauf mitteilt (MONITOR_*-Umgebung)."""

    unit: str
    service_result: str | None = None
    exit_code: str | None = None
    exit_status: str | None = None
    invocation_id: str | None = None

    @classmethod
    def from_env(cls, unit: str, env: Mapping[str, str]) -> FailureInfo:
        def get(name: str) -> str | None:
            return env.get(name) or None

        return cls(
            unit=unit,
            service_result=get("MONITOR_SERVICE_RESULT"),
            exit_code=get("MONITOR_EXIT_CODE"),
            exit_status=get("MONITOR_EXIT_STATUS"),
            invocation_id=get("MONITOR_INVOCATION_ID"),
        )


Runner = Callable[..., subprocess.CompletedProcess[str]]


def read_journal(
    info: FailureInfo, *, lines: int = JOURNAL_LINES, run: Runner = subprocess.run
) -> list[str]:
    """Letzte Journal-Zeilen des fehlgeschlagenen Laufs; leere Liste, wenn nicht lesbar."""
    if info.invocation_id:
        # Ausgaben des Prozesses (_SYSTEMD_INVOCATION_ID) ODER Meldungen von systemd zum Lauf
        match = [
            f"_SYSTEMD_INVOCATION_ID={info.invocation_id}",
            "+",
            f"INVOCATION_ID={info.invocation_id}",
        ]
    else:
        match = ["-u", info.unit]
    cmd = ["journalctl", "--no-pager", "-o", "cat", "-n", str(lines), *match]
    try:
        result = run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Journal nicht lesbar: %s", exc)
        return []
    if result.returncode != 0:
        log.warning("journalctl Exit %d: %s", result.returncode, result.stderr.strip())
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def build_failure_message(info: FailureInfo, host: str, journal: Sequence[str]) -> tuple[str, str]:
    """(Titel, Text) der Meldung. Der Text bleibt unter MAX_MESSAGE_BYTES; gekürzt wird vorn."""
    title = f"trading-bot: {info.unit} fehlgeschlagen"
    head = [f"Host: {host}"]
    if info.service_result:
        head.append(f"Ergebnis: {info.service_result}")
    if info.exit_code or info.exit_status:
        head.append(f"Exit: {info.exit_code or '?'} / Status {info.exit_status or '?'}")
    head.append(f"Details: journalctl -u {info.unit} -n 100")

    body = [_clip(line) for line in journal] or ["(keine Journal-Zeilen lesbar)"]
    # Älteste Zeilen zuerst verwerfen: Der eigentliche Fehler steht meist am Ende.
    dropped = False
    while len(body) > 1 and _size(head, body, dropped) > MAX_MESSAGE_BYTES:
        body.pop(0)
        dropped = True
    text = "\n".join(head) + "\n\n" + ("…\n" if dropped else "") + "\n".join(body)
    return title, text


def _clip(line: str) -> str:
    return line if len(line) <= MAX_LINE_CHARS else line[: MAX_LINE_CHARS - 1] + "…"


def _size(head: Sequence[str], body: Sequence[str], dropped: bool) -> int:
    text = "\n".join(head) + "\n\n" + ("…\n" if dropped else "") + "\n".join(body)
    return len(text.encode("utf-8"))


Opener = Callable[..., Any]


def send_ntfy(
    settings: NtfySettings,
    title: str,
    message: str,
    *,
    priority: int = 4,
    tags: Sequence[str] = ("warning",),
    attempts: int = 3,
    opener: Opener = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Veröffentlicht eine Nachricht (JSON-Publish, damit Umlaute im Titel sicher ankommen)."""
    payload = {
        "topic": settings.topic,
        "title": title,
        "message": message,
        "priority": priority,
        "tags": list(tags),
    }
    headers = {"Content-Type": "application/json"}
    if settings.token:
        headers["Authorization"] = f"Bearer {settings.token}"
    data = json.dumps(payload).encode("utf-8")

    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(settings.server, data=data, headers=headers, method="POST")
        try:
            with opener(request, timeout=15):
                return
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE_HTTP or attempt >= attempts:
                raise NotifyError(f"ntfy antwortet mit HTTP {exc.code}: {exc.reason}") from exc
            reason = f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt >= attempts:
                raise NotifyError(f"ntfy nicht erreichbar: {exc}") from exc
            reason = str(exc)
        delay = 5.0 * attempt
        log.warning(
            "ntfy fehlgeschlagen (Versuch %d/%d): %s – neuer Versuch in %.0fs",
            attempt,
            attempts,
            reason,
            delay,
        )
        sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover
