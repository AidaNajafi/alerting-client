from __future__ import annotations

import json

import httpx
import pytest

from alerting_client import AlertingClient
from alerting_client import client as client_mod


@pytest.fixture(autouse=True)
def _clear_dedupe():
    client_mod._dedupe_until.clear()
    yield
    client_mod._dedupe_until.clear()


def _patch_httpx(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", fake_client)


def test_skip_when_no_webhook():
    for raw in ("", "   "):
        c = AlertingClient(webhook_url=raw)
        result = c.fire("test_alert", message="hi")
        assert result["ok"] is True
        assert result["skipped"] is True
        assert result["reason"] == "no_webhook_url"


def test_payload_and_success(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(200, text="ok")

    _patch_httpx(monkeypatch, handler)
    c = AlertingClient(
        webhook_url="  https://example.com/hooks/x  ",
        channel=" #alert-system ",
        timeout=5,
    )
    result = c.fire(
        "emam_live_ws_disconnect",
        message="disconnected",
        labels={"component": "tadbir"},
    )
    assert result["ok"] is True
    assert result["skipped"] is False
    assert result["status_code"] == 200
    assert seen["url"] == "https://example.com/hooks/x"
    assert seen["body"]["channel"] == "alert-system"
    assert "emam_live_ws_disconnect" in seen["body"]["text"]
    assert "disconnected" in seen["body"]["text"]
    assert "tadbir" in seen["body"]["text"]


def test_positional_args_match_spec(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(200, text="ok")

    _patch_httpx(monkeypatch, handler)
    c = AlertingClient(webhook_url="https://example.com/hooks/x")
    result = c.fire("pos_alert", "hello", {"env": "staging"})
    assert result["ok"] is True
    assert "pos_alert" in seen["body"]["text"]
    assert "hello" in seen["body"]["text"]
    assert "staging" in seen["body"]["text"]


def test_dedupe_and_dedupe_disabled(monkeypatch):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, text="ok")

    _patch_httpx(monkeypatch, handler)
    c = AlertingClient(webhook_url="https://example.com/hooks/x", dedupe_ttl_seconds=60)
    assert c.fire("a", labels={"k": "v"})["skipped"] is False
    assert c.fire("a", labels={"k": "v"})["reason"] == "deduped"
    assert calls["n"] == 1
    assert c.fire("a", labels={"k": "v"}, dedupe=False)["skipped"] is False
    assert calls["n"] == 2


def test_failed_send_does_not_poison_dedupe(monkeypatch):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500, text="transient")
        return httpx.Response(200, text="ok")

    _patch_httpx(monkeypatch, handler)
    c = AlertingClient(webhook_url="https://example.com/hooks/x", dedupe_ttl_seconds=60)
    first = c.fire("retry_me", labels={"k": "v"})
    assert first["ok"] is False
    assert first["reason"] == "http_error"

    second = c.fire("retry_me", labels={"k": "v"})
    assert second["ok"] is True
    assert second["skipped"] is False
    assert calls["n"] == 2

    third = c.fire("retry_me", labels={"k": "v"})
    assert third["skipped"] is True
    assert third["reason"] == "deduped"
    assert calls["n"] == 2


def test_fail_soft_and_raise_on_error_http(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="nope")

    _patch_httpx(monkeypatch, handler)
    c = AlertingClient(webhook_url="https://example.com/hooks/x")
    result = c.fire("x", raise_on_error=False)
    assert result["ok"] is False
    assert result["reason"] == "http_error"
    assert result["status_code"] == 500

    with pytest.raises(httpx.HTTPStatusError):
        c.fire("x", raise_on_error=True)


def test_fail_soft_and_raise_on_error_network(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    _patch_httpx(monkeypatch, handler)
    c = AlertingClient(webhook_url="https://example.com/hooks/x")
    result = c.fire("net_err", raise_on_error=False)
    assert result["ok"] is False
    assert result["reason"] == "network_error"
    assert result["status_code"] is None

    with pytest.raises(httpx.ConnectError):
        c.fire("net_err", raise_on_error=True)


def test_env_configuration(monkeypatch):
    monkeypatch.setenv("ALERTING_WEBHOOK_URL", "https://example.com/hooks/env")
    monkeypatch.setenv("ALERTING_CHANNEL", "#ops")
    monkeypatch.setenv("ALERTING_TIMEOUT_SECONDS", "-5")
    c = AlertingClient()
    assert c.webhook_url == "https://example.com/hooks/env"
    assert c.channel == "ops"
    assert c.timeout == 10.0

    monkeypatch.setenv("ALERTING_TIMEOUT_SECONDS", "3.5")
    assert AlertingClient().timeout == 3.5
