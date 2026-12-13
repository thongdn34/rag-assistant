"""`scripts.send_alert`: posts to the webhook without ever printing its URL."""

from typing import Any

import httpx
import pytest

from scripts import send_alert

_URL = "https://hooks.example.invalid/services/secret-token"


def test_posts_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, Any]] = []

    def post(url: str, *, json: Any, timeout: float) -> httpx.Response:
        sent.append((url, json))
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setenv("ALERT_WEBHOOK_URL", _URL)
    monkeypatch.setattr(httpx, "post", post)
    assert send_alert.send("backup failed")
    assert sent == [(_URL, {"text": "backup failed"})]


def test_a_failure_does_not_print_the_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def post(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(404, request=httpx.Request("POST", url))

    monkeypatch.setenv("ALERT_WEBHOOK_URL", _URL)
    monkeypatch.setattr(httpx, "post", post)
    assert not send_alert.send("backup failed")
    output = capsys.readouterr()
    assert "secret-token" not in output.out + output.err


def test_without_a_webhook_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "")
    assert send_alert.send("backup failed")
