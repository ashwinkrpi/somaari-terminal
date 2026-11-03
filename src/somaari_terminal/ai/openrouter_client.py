"""OpenRouter chat completions over httpx2: the primary generator (`openrouter/free`).

The Free Models Router picks a random free model per request from those that support what the
request needs, so we ask for strict json_schema output (plus provider.require_parameters) and
it only picks models that can honour it. The response's `model` names the model that answered.
Free reasoning models count their thinking against max_tokens, hence the extra headroom.

Docs (read 2026-09-28): openrouter.ai/docs — guides/routing/routers/free-router,
guides/features/structured-outputs, api_reference/limits, api_reference/errors-and-debugging,
api_reference/streaming, guides/best-practices/reasoning-tokens.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from typing import Any

from somaari_terminal.ai.generator import (
    COMMAND_SCHEMA,
    COMMAND_SCHEMA_NAME,
    ProviderError,
    Reply,
    cloud_available,
    status_error,
)
from somaari_terminal.config import AppConfig

API_KEY_ENV = "OPENROUTER_API_KEY"
BASE_URL = "https://openrouter.ai/api/v1"
APP_TITLE = "somaari-terminal"
CONNECT_TIMEOUT_S = 10.0


def _error_detail(body: Any) -> str:
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return str(body["error"].get("message", ""))[:200]
    return ""


class OpenRouterClient:
    name = "openrouter"

    def __init__(self, cfg: AppConfig, transport: Any = None):
        """`transport` (an httpx2 transport) is for tests only."""
        self._cfg = cfg
        self._transport = transport
        self._client: Any = None
        self._lock = threading.Lock()

    @property
    def model(self) -> str:
        return self._cfg.generator.models["openrouter"]

    def available(self) -> tuple[bool, str]:
        return cloud_available(self._cfg, API_KEY_ENV)

    def _http(self) -> Any:
        with self._lock:
            if self._client is None:
                import httpx2

                self._client = httpx2.Client(
                    base_url=BASE_URL,
                    timeout=httpx2.Timeout(
                        self._cfg.generator.timeouts["openrouter"], connect=CONNECT_TIMEOUT_S
                    ),
                    transport=self._transport,
                )
            return self._client

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {os.environ.get(API_KEY_ENV, '').strip()}",
            "X-Title": APP_TITLE,
        }

    def _check(self) -> None:
        ok, reason = self.available()
        if not ok:  # never send anything when cloud is off or there is no key
            raise ProviderError("unavailable", f"OpenRouter not available ({reason})")

    def _body(self, system: str, user: str, max_tokens: int) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens + self._cfg.generator.openrouter_reasoning_tokens,
        }

    def complete_json(self, system: str, user: str, max_tokens: int) -> Reply:
        self._check()
        import httpx2

        body = self._body(system, user, max_tokens)
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": COMMAND_SCHEMA_NAME, "strict": True, "schema": COMMAND_SCHEMA},
        }
        body["provider"] = {"require_parameters": True}
        try:
            response = self._http().post("/chat/completions", json=body, headers=self._headers())
        except httpx2.TimeoutException:
            raise ProviderError("timeout", "OpenRouter timed out") from None
        except httpx2.HTTPError as e:
            raise ProviderError("offline", f"cannot reach OpenRouter ({type(e).__name__})") from e
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code != 200:
            raise status_error(response.status_code, _error_detail(data))
        return parse_completion(data)

    def stream_text(
        self, system: str, user: str, max_tokens: int, cancel: threading.Event | None = None
    ) -> Iterator[tuple[str, str]]:
        self._check()
        import httpx2

        body = self._body(system, user, max_tokens)
        body["stream"] = True
        try:
            with self._http().stream(
                "POST", "/chat/completions", json=body, headers=self._headers()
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
                    model, chunk = event
                    yield model, chunk
        except httpx2.TimeoutException:
            raise ProviderError("timeout", "OpenRouter timed out") from None
        except httpx2.HTTPError as e:
            raise ProviderError("offline", f"cannot reach OpenRouter ({type(e).__name__})") from e

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None


def parse_completion(data: Any) -> Reply:
    """A non-streaming chat completion → Reply. Errors-in-200 and empty/cut answers raise."""
    if not isinstance(data, dict):
        raise ProviderError("invalid", "OpenRouter returned no JSON")
    if isinstance(data.get("error"), dict):
        code = data["error"].get("code")
        raise status_error(code if isinstance(code, int) else 502, _error_detail(data))
    try:
        choice = data["choices"][0]
        content = choice["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("invalid", "OpenRouter answer has no message") from None
    model = str(data.get("model") or "unknown")
    if choice.get("finish_reason") == "length" or not content.strip():
        raise ProviderError("invalid", f"{model} ran out of tokens or answered nothing")
    return Reply(text=content, model=model)


DONE = object()


def parse_sse_line(line: str) -> tuple[str, str] | object | None:
    """One SSE line → (model, text), DONE, or None (comment/blank/no text). Errors raise."""
    if not line or line.startswith(":"):
        return None  # keep-alive comments such as ": OPENROUTER PROCESSING"
    if not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if payload == "[DONE]":
        return DONE
    try:
        data = json.loads(payload)
    except ValueError:
        raise ProviderError("invalid", "OpenRouter sent a malformed stream event") from None
    if isinstance(data.get("error"), dict):  # mid-stream error: HTTP status is still 200
        code = data["error"].get("code")
        raise status_error(code if isinstance(code, int) else 502, _error_detail(data))
    try:
        delta = data["choices"][0].get("delta") or {}
    except (KeyError, IndexError, TypeError, AttributeError):
        return None
    text = delta.get("content") or ""
    return (str(data.get("model") or "unknown"), text) if text else None
