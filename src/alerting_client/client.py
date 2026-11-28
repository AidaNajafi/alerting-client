from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from typing import Any

import httpx

logger = logging.getLogger("alerting_client")

_dedupe_lock = threading.Lock()
_dedupe_until: dict[str, float] = {}


def _dedupe_key(name: str, labels: dict[str, str]) -> str:
    label_part = ",".join(f"{k}={labels[k]}" for k in sorted(labels))
    raw = f"{name}|{label_part}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _prune_dedupe(now: float) -> None:
    """Drop expired dedupe entries (caller holds ``_dedupe_lock``)."""
    expired = [k for k, until in _dedupe_until.items() if now >= until]
    for k in expired:
        del _dedupe_until[k]


def _format_text(name: str, message: str, labels: dict[str, str]) -> str:
    lines = [f"**[{name}]**"]
    if message.strip():
        lines.append(message.strip())
    for key in sorted(labels):
        lines.append(f"**{key}:** `{labels[key]}`")
    return "\n".join(lines)


class AlertingClient:
    """Send notify-only alerts to a Mattermost-compatible incoming webhook."""

    def __init__(
        self,
        webhook_url: str | None = None,
        *,
        channel: str | None = None,
        timeout: float | None = None,
        dedupe_ttl_seconds: float = 60.0,
    ) -> None:
        raw_url = (
            webhook_url
            if webhook_url is not None
            else os.getenv("ALERTING_WEBHOOK_URL")
        )
        self.webhook_url = (raw_url or "").strip()

        raw_channel = (
            channel
            if channel is not None
            else os.getenv("ALERTING_CHANNEL")
        )
        self.channel = (raw_channel or "").strip().lstrip("#")

        if timeout is not None:
            self.timeout = float(timeout)
        else:
            raw = (os.getenv("ALERTING_TIMEOUT_SECONDS") or "").strip()
            try:
                parsed = float(raw) if raw else 10.0
                self.timeout = parsed if parsed > 0 else 10.0
            except ValueError:
                self.timeout = 10.0
        self.dedupe_ttl_seconds = float(dedupe_ttl_seconds)

    def fire(
        self,
        name: str,
        message: str = "",
        labels: dict[str, Any] | None = None,
        *,
        dedupe: bool = True,
        raise_on_error: bool = False,
    ) -> dict[str, Any]:
        """POST an alert to the configured webhook.

        Returns a result dict. By default never raises (fail-soft).
        """
        clean_labels = {
            str(k): str(v) for k, v in (labels or {}).items() if v is not None
        }

        if not self.webhook_url:
            logger.warning("ALERTING_WEBHOOK_URL unset — skip fire name=%s", name)
            return {
                "ok": True,
                "skipped": True,
                "reason": "no_webhook_url",
                "status_code": None,
            }

        key: str | None = None
        if dedupe and self.dedupe_ttl_seconds > 0:
            key = _dedupe_key(name, clean_labels)
            now = time.monotonic()
            with _dedupe_lock:
                _prune_dedupe(now)
                if now < _dedupe_until.get(key, 0.0):
                    return {
                        "ok": True,
                        "skipped": True,
                        "reason": "deduped",
                        "status_code": None,
                    }

        payload: dict[str, Any] = {
            "text": _format_text(name, message, clean_labels),
        }
        if self.channel:
            payload["channel"] = self.channel

        try:
            with httpx.Client(timeout=self.timeout, trust_env=False) as client:
                response = client.post(self.webhook_url, json=payload)
            if response.is_error:
                result = {
                    "ok": False,
                    "skipped": False,
                    "reason": "http_error",
                    "status_code": response.status_code,
                }
                if raise_on_error:
                    response.raise_for_status()
                logger.error(
                    "webhook failed status=%s body=%s",
                    response.status_code,
                    response.text[:200],
                )
                return result
            if key is not None:
                with _dedupe_lock:
                    _dedupe_until[key] = time.monotonic() + self.dedupe_ttl_seconds
            return {
                "ok": True,
                "skipped": False,
                "reason": None,
                "status_code": response.status_code,
            }
        except Exception as exc:
            logger.exception("webhook request failed name=%s", name)
            if raise_on_error:
                raise
            return {
                "ok": False,
                "skipped": False,
                "reason": "network_error",
                "status_code": None,
                "error": str(exc),
            }
