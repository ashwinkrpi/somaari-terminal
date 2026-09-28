"""Claude via the official anthropic SDK: the generator's fallback.

The SDK (~1 s to import on the Pi, 18 MB) is imported only when a request actually falls back
to Claude. `max_retries=0`: the provider chain is the retry. Proposals use structured outputs
(`output_config.format` json_schema, supported by Claude Haiku 4.5); answers stream.

Docs (read 2026-09-28): platform.claude.com/docs — build-with-claude/structured-outputs,
models overview (`claude-haiku-4-5`, snapshot `claude-haiku-4-5-20251001`), Python SDK 1.x.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

from somaari_ai.ai.generator import (
    COMMAND_SCHEMA,
    ProviderError,
    Reply,
    cloud_available,
    status_error,
)
from somaari_ai.config import AppConfig

API_KEY_ENV = "ANTHROPIC_API_KEY"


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

    def _sdk(self) -> Any:
        with self._lock:
            if self._client is None:
                import os

                import anthropic

                http_client = (
                    anthropic.DefaultHttpxClient(transport=self._transport)
                    if self._transport is not None
                    else None
                )
                # The key is passed explicitly so the SDK never falls back to other credential
                # sources (profiles, tokens) the user didn't give this app.
                self._client = anthropic.Anthropic(
                    api_key=os.environ.get(API_KEY_ENV, "").strip(),
                    timeout=self._cfg.generator.timeouts["anthropic"],
                    max_retries=0,
                    http_client=http_client,
                )
            return self._client

    def _check(self) -> None:
        ok, reason = self.available()
        if not ok:  # never send anything when cloud is off or there is no key
            raise ProviderError("unavailable", f"Claude not available ({reason})")

    def complete_json(self, system: str, user: str, max_tokens: int) -> Reply:
        self._check()
        client = self._sdk()
        with _mapped_errors():
            message = client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"format": {"type": "json_schema", "schema": COMMAND_SCHEMA}},
            )
        model = str(message.model or self.model)
        if message.stop_reason in ("refusal", "max_tokens"):
            raise ProviderError("invalid", f"{model} stopped: {message.stop_reason}")
        text = "".join(b.text for b in message.content if b.type == "text")
        if not text.strip():
            raise ProviderError("invalid", f"{model} answered nothing")
        return Reply(text=text, model=model)

    def stream_text(
        self, system: str, user: str, max_tokens: int, cancel: threading.Event | None = None
    ) -> Iterator[tuple[str, str]]:
        self._check()
        client = self._sdk()
        with (
            _mapped_errors(),
            client.messages.stream(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            ) as stream,
        ):
            for text in stream.text_stream:
                if cancel is not None and cancel.is_set():
                    return  # leaving the block closes the stream
                snapshot = stream.current_message_snapshot
                yield str(getattr(snapshot, "model", "") or self.model), text

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None


class _mapped_errors:  # noqa: N801 (used as a context manager)
    """SDK exceptions → ProviderError, most specific first. Keys never reach the message."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc is None or isinstance(exc, ProviderError | GeneratorExit):
            return False
        import anthropic

        if isinstance(exc, anthropic.APITimeoutError):
            raise ProviderError("timeout", "Claude timed out") from None
        if isinstance(exc, anthropic.APIConnectionError):
            raise ProviderError("offline", "cannot reach the Claude API") from None
        if isinstance(exc, anthropic.APIStatusError):
            raise status_error(exc.status_code, _api_message(exc.body)) from None
        if isinstance(exc, anthropic.APIResponseValidationError):
            raise ProviderError("invalid", "unexpected Claude API response") from None
        return False


def _api_message(body: Any) -> str:
    """The `error.message` of a Claude API error body (redacted by ProviderError), if any."""
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return str(body["error"].get("message", ""))[:200]
    return ""
