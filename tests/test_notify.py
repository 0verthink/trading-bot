from __future__ import annotations

import io
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from bot.cli import main
from bot.config import ConfigError, NtfySettings, load_ntfy_settings
from bot.notify import (
    MAX_MESSAGE_BYTES,
    FailureInfo,
    NotifyError,
    build_failure_message,
    read_journal,
    send_ntfy,
)

SETTINGS = NtfySettings(server="https://ntfy.example.org", topic="bot-alerts", token="tk_abc")


class FakeOpener:
    """Ersetzt urlopen: zeichnet Requests auf, wirft nacheinander die vorgegebenen Fehler."""

    def __init__(self, errors: list[Exception] | None = None) -> None:
        self.errors = list(errors or [])
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        self.requests.append(request)
        if self.errors:
            raise self.errors.pop(0)
        return io.BytesIO(b"{}")


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://ntfy.example.org", code, "Fehler", {}, None)  # type: ignore[arg-type]


@pytest.fixture
def no_ntfy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leert NTFY_* und stellt den Ursprungszustand danach wieder her, auch wenn
    load_dotenv die Variablen während des Tests gesetzt hat."""
    for key in ("NTFY_URL", "NTFY_TOKEN"):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)


# --- Konfiguration ---------------------------------------------------------------------------


@pytest.mark.usefixtures("no_ntfy_env")
@pytest.mark.parametrize(
    ("url", "server", "topic"),
    [
        ("https://ntfy.sh/bot-x1Y2", "https://ntfy.sh", "bot-x1Y2"),
        ("http://10.0.0.5:8080/alerts/", "http://10.0.0.5:8080", "alerts"),
        ("https://example.org/ntfy/alerts", "https://example.org/ntfy", "alerts"),
    ],
)
def test_ntfy_url_is_split_into_server_and_topic(
    tmp_path: Path, url: str, server: str, topic: str
) -> None:
    env = tmp_path / ".env"
    env.write_text(f"NTFY_URL={url}\n", encoding="utf-8")
    settings = load_ntfy_settings(env)
    assert (settings.server, settings.topic, settings.token) == (server, topic, None)


@pytest.mark.usefixtures("no_ntfy_env")
@pytest.mark.parametrize(
    "url",
    ["", "ntfy.sh/alerts", "ftp://ntfy.sh/alerts", "https://ntfy.sh/", "https://ntfy.sh/a?x=1"],
)
def test_invalid_ntfy_url_rejected(tmp_path: Path, url: str) -> None:
    env = tmp_path / ".env"
    env.write_text(f"NTFY_URL={url}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="NTFY_URL"):
        load_ntfy_settings(env)


# --- Nachricht -------------------------------------------------------------------------------


def test_failure_info_from_systemd_env() -> None:
    env = {
        "MONITOR_SERVICE_RESULT": "exit-code",
        "MONITOR_EXIT_CODE": "exited",
        "MONITOR_EXIT_STATUS": "1",
        "MONITOR_INVOCATION_ID": "abc123",
        "MONITOR_UNIT": "bot-daily.service",
    }
    info = FailureInfo.from_env("bot-daily.service", env)
    assert info == FailureInfo("bot-daily.service", "exit-code", "exited", "1", "abc123")
    assert FailureInfo.from_env("x.service", {}) == FailureInfo("x.service")


def test_message_contains_unit_result_and_journal() -> None:
    info = FailureInfo("bot-daily.service", "exit-code", "exited", "1")
    title, text = build_failure_message(info, "ct120", ["Starte 'daily'", "APIError 500"])
    assert title == "trading-bot: bot-daily.service fehlgeschlagen"
    assert "Host: ct120" in text
    assert "Ergebnis: exit-code" in text
    assert "Exit: exited / Status 1" in text
    assert text.endswith("Starte 'daily'\nAPIError 500")


def test_message_without_journal_says_so() -> None:
    _, text = build_failure_message(FailureInfo("bot-fetch.service"), "h", [])
    assert "(keine Journal-Zeilen lesbar)" in text
    assert "Ergebnis" not in text


def test_long_journal_is_cut_from_the_front() -> None:
    journal = [f"Zeile {i:03d} " + "ä" * 250 for i in range(40)]
    _, text = build_failure_message(FailureInfo("bot-daily.service"), "h", journal)
    assert len(text.encode("utf-8")) <= MAX_MESSAGE_BYTES
    assert "…\nZeile" in text  # Kürzung ist markiert
    assert "Zeile 039" in text  # letzte Zeile (meist der Fehler) bleibt erhalten
    assert "Zeile 000" not in text


def test_overlong_line_is_clipped() -> None:
    _, text = build_failure_message(FailureInfo("u"), "h", ["x" * 1000])
    assert "x" * 299 + "…" in text
    assert "x" * 300 not in text


# --- Journal ---------------------------------------------------------------------------------


def _fake_run(stdout: str = "", returncode: int = 0, calls: list[list[str]] | None = None) -> Any:
    def run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if calls is not None:
            calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout, "Fehler")

    return run


def test_journal_by_invocation_id() -> None:
    calls: list[list[str]] = []
    info = FailureInfo("bot-daily.service", invocation_id="abc")
    lines = read_journal(info, run=_fake_run("a\n\nb\n", calls=calls))
    assert lines == ["a", "b"]
    assert calls[0][-3:] == ["_SYSTEMD_INVOCATION_ID=abc", "+", "INVOCATION_ID=abc"]


def test_journal_falls_back_to_unit() -> None:
    calls: list[list[str]] = []
    read_journal(FailureInfo("bot-daily.service"), run=_fake_run(calls=calls))
    assert calls[0][-2:] == ["-u", "bot-daily.service"]


def test_journal_errors_give_empty_list() -> None:
    assert read_journal(FailureInfo("u"), run=_fake_run("x", returncode=1)) == []

    def missing(*_: Any, **__: Any) -> Any:
        raise FileNotFoundError("journalctl")

    assert read_journal(FailureInfo("u"), run=missing) == []


# --- Versand ---------------------------------------------------------------------------------


def test_send_posts_json_with_token() -> None:
    opener = FakeOpener()
    send_ntfy(SETTINGS, "Titel mit Ümlaut", "Text", opener=opener, sleep=lambda _: None)
    (request,) = opener.requests
    assert request.full_url == "https://ntfy.example.org"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer tk_abc"
    assert isinstance(request.data, bytes)
    payload = json.loads(request.data)
    assert payload == {
        "topic": "bot-alerts",
        "title": "Titel mit Ümlaut",
        "message": "Text",
        "priority": 4,
        "tags": ["warning"],
    }


def test_send_without_token_has_no_auth_header() -> None:
    opener = FakeOpener()
    send_ntfy(SETTINGS.model_copy(update={"token": None}), "t", "m", opener=opener)
    assert opener.requests[0].get_header("Authorization") is None


def test_send_retries_transient_errors() -> None:
    opener = FakeOpener([urllib.error.URLError("DNS"), _http_error(503)])
    delays: list[float] = []
    send_ntfy(SETTINGS, "t", "m", opener=opener, sleep=delays.append)
    assert len(opener.requests) == 3
    assert delays == [5.0, 10.0]


def test_send_gives_up_after_attempts() -> None:
    opener = FakeOpener([urllib.error.URLError("weg")] * 3)
    with pytest.raises(NotifyError, match="nicht erreichbar"):
        send_ntfy(SETTINGS, "t", "m", opener=opener, sleep=lambda _: None)
    assert len(opener.requests) == 3


def test_send_does_not_retry_auth_error() -> None:
    opener = FakeOpener([_http_error(403)])
    with pytest.raises(NotifyError, match="HTTP 403"):
        send_ntfy(SETTINGS, "t", "m", opener=opener, sleep=lambda _: None)
    assert len(opener.requests) == 1


# --- CLI -------------------------------------------------------------------------------------


@pytest.mark.usefixtures("no_ntfy_env")
def test_cli_notify_works_with_broken_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auch eine kaputte config.yaml darf die Fehlermeldung nicht verhindern."""
    cfg = tmp_path / "config.yaml"
    cfg.write_text("watchlist: [kaputt\n", encoding="utf-8")
    (tmp_path / ".env").write_text("NTFY_URL=https://ntfy.example.org/alerts\n", encoding="utf-8")
    for key, value in {
        "MONITOR_SERVICE_RESULT": "exit-code",
        "MONITOR_EXIT_STATUS": "2",
        "MONITOR_INVOCATION_ID": "inv1",
    }.items():
        monkeypatch.setenv(key, value)

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr("bot.notify.read_journal", lambda info: ["Konfigurationsfehler: x"])
    monkeypatch.setattr(
        "bot.notify.send_ntfy", lambda settings, title, text, **_: sent.append((title, text))
    )

    assert main(["--config", str(cfg), "notify", "bot-fetch.service"]) == 0
    ((title, text),) = sent
    assert title == "trading-bot: bot-fetch.service fehlgeschlagen"
    assert "Status 2" in text
    assert text.endswith("Konfigurationsfehler: x")


@pytest.mark.usefixtures("no_ntfy_env")
def test_cli_notify_without_url_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("", encoding="utf-8")
    assert main(["--config", str(cfg), "notify", "--test"]) == 2
    assert "NTFY_URL fehlt" in capsys.readouterr().err


@pytest.mark.usefixtures("no_ntfy_env")
def test_cli_notify_send_error_gives_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("", encoding="utf-8")
    (tmp_path / ".env").write_text("NTFY_URL=https://ntfy.example.org/alerts\n", encoding="utf-8")

    def fail(*_: Any, **__: Any) -> None:
        raise NotifyError("ntfy nicht erreichbar")

    monkeypatch.setattr("bot.notify.send_ntfy", fail)
    assert main(["--config", str(cfg), "notify", "--test"]) == 1


def test_cli_notify_needs_unit_or_test() -> None:
    with pytest.raises(SystemExit):
        main(["notify"])
