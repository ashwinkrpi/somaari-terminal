"""Claude Messages API over httpx2: the generator's fallback.

Raw HTTP rather than the anthropic SDK: the app makes one kind of request (POST /v1/messages,
plain or streamed) and the SDK cost 18 MB on disk and ~1 s to import on the Pi. No retries:
the provider chain is the retry. Proposals use structured outputs (`output_config.format`
json_schema, supported by Claude Haiku 4.5); answers stream as server-sent events.

`anthropic-version` stays at 2023-06-01, the version anthropic SDK 1.x sent, so requests and
responses are unchanged by the switch.

Docs (read 2026-10-23): platform.claude.com/docs — api/messages, build-with-claude/streaming
(event types, `error` events mid-stream), api/errors (error types and statuses),
build-with-claude/structured-outputs, models overview (`claude-haiku-4-5`).
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from typing import Any

from somaari_terminal.ai.generator import (
    COMMAND_SCHEMA,
    ProviderError,
    Reply,
    cloud_available,
    status_error,
)
from somaari_terminal.config import AppConfig

API_KEY_ENV = "ANTHROPIC_API_KEY"
BASE_URL = "https://api.anthropic.com/v1"
API_VERSION = "2023-06-01"
CONNECT_TIMEOUT_S = 10.0

# Error `type` → HTTP status, for `error` events inside a 200 stream (api/errors).
ERROR_STATUS = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "api_error": 500,
    "overloaded_error": 529,
}


def _error_detail(body: Any) -> str:
    """The `error.message` of a Claude API error body (redacted by ProviderError), if any."""
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return str(body["error"].get("message", ""))[:200]
    return ""


class AnthropicClient:
    name = "anthropic"

    def __init__(self, cfg: AppConfig, transport: Any = None):
        """`transport` (an httpx2 transport) is for tests only."""
        self._cfg = cfg
        self._transport = transport
        self._client: Any = None
        self._lock = threading.Lock()

    @property
    def model(self) -> str:
        return self._cfg.generator.models["anthropic"]

    def available(self) -> tuple[bool, str]:
        return cloud_available(self._cfg, API_KEY_ENV)

    def _http(self) -> Any:
        with self._lock:
            if self._client is None:
                import httpx2

                timeout = self._cfg.generator.timeouts["anthropic"]
                self._client = httpx2.Client(
                    base_url=BASE_URL,
                    timeout=httpx2.Timeout(timeout, connect=min(CONNECT_TIMEOUT_S, timeout)),
                    transport=self._transport,
                )
            return self._client

    def _headers(self) -> dict[str, str]:
        # Only the key from .env: never other credential sources the user didn't give this app.
        return {
            "x-api-key": os.environ.get(API_KEY_ENV, "").strip(),
            "anthropic-version": API_VERSION,
            "accept": "application/json",  # what the SDK sent, also for streams
        }

    def _check(self) -> None:
        ok, reason = self.available()
        if not ok:  # never send anything when cloud is off or there is no key
            raise ProviderError("unavailable", f"Claude not available ({reason})")

    def _body(self, system: str, user: str, max_tokens: int) -> dict[str, Any]:
        return {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }

    def complete_json(self, system: str, user: str, max_tokens: int) -> Reply:
        self._check()
        import httpx2

        body = self._body(system, user, max_tokens)
        body["output_config"] = {"format": {"type": "json_schema", "schema": COMMAND_SCHEMA}}
        try:
            response = self._http().post("/messages", json=body, headers=self._headers())
        except httpx2.TimeoutException:
            raise ProviderError("timeout", "Claude timed out") from None
        except httpx2.HTTPError as e:
            raise ProviderError(
                "offline", f"cannot reach the Claude API ({type(e).__name__})"
            ) from e
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code != 200:
            raise status_error(response.status_code, _error_detail(data))
        return parse_message(data, self.model)

    def stream_text(
        self, system: str, user: str, max_tokens: int, cancel: threading.Event | None = None
    ) -> Iterator[tuple[str, str]]:
        self._check()
        import httpx2

        body = self._body(system, user, max_tokens)
        body["stream"] = True
        model = self.model
        try:
            with self._http().stream(
                "POST", "/messages", json=body, headers=self._headers()
            ) as response:
                if response.status_code != 200:
                    response.read()
                    try:
                        detail = _error_detail(response.json())
                    except ValueError:
                        detail = ""
                    raise status_error(response.status_code, detail)
                for line in response.iter_lines():
                    if cancel is not None and cancel.is_set():
                        return  # leaving the block closes the connection, which stops the model
                    event = parse_sse_line(line)
                    if event is None:
                        continue
                    if event is DONE:
                        return
                    kind, value = event
                    if kind == "model":
                        model = value or model
                    else:
                        yield model, value
        except httpx2.TimeoutException:
            raise ProviderError("timeout", "Claude timed out") from None
        except httpx2.HTTPError as e:
            raise ProviderError(
                "offline", f"cannot reach the Claude API ({type(e).__name__})"
            ) from e

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None


def parse_message(data: Any, requested_model: str) -> Reply:
    """A Messages API response → Reply. Refusals, cut-off and empty answers raise."""
    if not isinstance(data, dict) or not isinstance(data.get("content"), list):
        raise ProviderError("invalid", "unexpected Claude API response")
    model = str(data.get("model") or requested_model)
    stop = data.get("stop_reason")
    if stop in ("refusal", "max_tokens"):
        raise ProviderError("invalid", f"{model} stopped: {stop}")
    text = "".join(
        str(b.get("text", ""))
        for b in data["content"]
        if isinstance(b, dict) and b.get("type") == "text"
    )
    if not text.strip():
        raise ProviderError("invalid", f"{model} answered nothing")
    return Reply(text=text, model=model)


DONE = object()


def parse_sse_line(line: str) -> tuple[str, str] | object | None:
    """One SSE line → ("model", id), ("text", chunk), DONE, or None. `error` events raise.

    Only `data:` lines are read: each carries its event's `type`, so the `event:` lines that
    precede them add nothing. Unknown event types (pings, thinking, future ones) are skipped.
    """
    if not line.startswith("data:"):
        return None
    try:
        data = json.loads(line[5:].strip())
    except ValueError:
        raise ProviderError("invalid", "Claude sent a malformed stream event") from None
    if not isinstance(data, dict):
        return None
    kind = data.get("type")
    if kind == "error":  # mid-stream error (e.g. overloaded): the HTTP status is still 200
        error = data.get("error") if isinstance(data.get("error"), dict) else {}
        raise status_error(ERROR_STATUS.get(str(error.get("type")), 502), _error_detail(data))
    if kind == "message_stop":
        return DONE
    if kind == "message_start" and isinstance(data.get("message"), dict):
        return "model", str(data["message"].get("model") or "")
    if kind == "content_block_delta" and isinstance(data.get("delta"), dict):
        delta = data["delta"]
        if delta.get("type") == "text_delta" and delta.get("text"):
            return "text", str(delta["text"])
    return None
