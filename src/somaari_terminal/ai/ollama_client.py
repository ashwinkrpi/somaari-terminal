"""Optional local generator via Ollama's HTTP API (httpx2). Off by default (RAM on the Pi).

Only used when `ollama.enabled` is true. It is detected, never started, never installed, and
never asked to pull a model. With `enabled: false` nothing here ever opens a connection.
Health (`GET /api/version`) is checked on demand and cached for a minute. No polling.

Docs: github.com/ollama/ollama/blob/main/docs/api.md (/api/version, /api/tags, /api/chat with
`format` = JSON schema, `options.num_predict`, NDJSON streaming).
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from typing import Any

from somaari_terminal.ai.generator import COMMAND_SCHEMA, ProviderError, Reply, status_error
from somaari_terminal.config import AppConfig

PROBE_TIMEOUT_S = 1.0
PROBE_CACHE_S = 60.0


def not_running_message(host: str) -> str:
    return f"Ollama not running ({host})."


class OllamaClient:
    name = "ollama"

    def __init__(self, cfg: AppConfig, transport: Any = None, clock=time.monotonic):
        """`transport` (an httpx2 transport) and `clock` are for tests only."""
        self._cfg = cfg
        self._transport = transport
        self._clock = clock
        self._client: Any = None
        self._lock = threading.Lock()
        self._probe: tuple[float, bool, str] | None = None  # (checked at, ok, reason)

    @property
    def host(self) -> str:
        return self._cfg.ollama.host.rstrip("/")

    def _http(self) -> Any:
        with self._lock:
            if self._client is None:
                import httpx2

                self._client = httpx2.Client(
                    base_url=self.host,
                    timeout=httpx2.Timeout(self._cfg.ollama.timeout_s, connect=PROBE_TIMEOUT_S),
                    transport=self._transport,
                )
            return self._client

    def available(self) -> tuple[bool, str]:
        if not self._cfg.ollama.enabled:
            return False, "off"
        now = self._clock()
        if self._probe is not None and now - self._probe[0] < PROBE_CACHE_S:
            return self._probe[1], self._probe[2]
        ok, reason = self._check_running()
        self._probe = (now, ok, reason)
        return ok, reason

    def _check_running(self) -> tuple[bool, str]:
        import httpx2

        try:
            response = self._http().get("/api/version", timeout=PROBE_TIMEOUT_S)
        except httpx2.HTTPError:
            return False, not_running_message(self.host)
        if response.status_code != 200:
            return False, not_running_message(self.host)
        return True, "ok"

    def _require(self) -> None:
        if not self._cfg.ollama.enabled:
            raise ProviderError("unavailable", "Ollama is off")

    def _post(self, body: dict[str, Any]) -> Any:
        import httpx2

        try:
            return self._http().post("/api/chat", json=body)
        except httpx2.TimeoutException:
            raise ProviderError("timeout", "Ollama timed out") from None
        except httpx2.HTTPError:
            self._probe = None
            raise ProviderError("offline", not_running_message(self.host)) from None

    def _body(self, system: str, user: str, max_tokens: int, stream: bool) -> dict[str, Any]:
        return {
            "model": self._cfg.ollama.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": stream,
            "options": {"num_predict": max_tokens},
        }

    def _raise_for(self, status: int, body: Any) -> None:
        detail = body.get("error", "") if isinstance(body, dict) else ""
        if status == 404 and "not found" in str(detail).lower():
            model = self._cfg.ollama.model
            raise ProviderError("unavailable", f"model {model} not installed in Ollama")
        raise status_error(status, str(detail)[:200])

    def complete_json(self, system: str, user: str, max_tokens: int) -> Reply:
        self._require()
        body = self._body(system, user, max_tokens, stream=False)
        body["format"] = COMMAND_SCHEMA
        response = self._post(body)
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code != 200:
            self._raise_for(response.status_code, data)
        try:
            content = data["message"]["content"] or ""
        except (KeyError, TypeError):
            raise ProviderError("invalid", "Ollama answer has no message") from None
        model = str(data.get("model") or self._cfg.ollama.model)
        if data.get("done_reason") == "length" or not content.strip():
            raise ProviderError("invalid", f"{model} ran out of tokens or answered nothing")
        return Reply(text=content, model=model)

    def stream_text(
        self, system: str, user: str, max_tokens: int, cancel: threading.Event | None = None
    ) -> Iterator[tuple[str, str]]:
        self._require()
        import httpx2

        body = self._body(system, user, max_tokens, stream=True)
        try:
            with self._http().stream("POST", "/api/chat", json=body) as response:
                if response.status_code != 200:
                    response.read()
                    try:
                        data = response.json()
                    except ValueError:
                        data = None
                    self._raise_for(response.status_code, data)
                for line in response.iter_lines():
                    if cancel is not None and cancel.is_set():
                        return
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        raise ProviderError("invalid", "Ollama sent a malformed chunk") from None
                    if data.get("error"):
                        raise ProviderError("server", str(data["error"])[:200])
                    text = (data.get("message") or {}).get("content") or ""
                    if text:
                        yield str(data.get("model") or self._cfg.ollama.model), text
                    if data.get("done"):
                        return
        except httpx2.TimeoutException:
            raise ProviderError("timeout", "Ollama timed out") from None
        except httpx2.HTTPError:
            self._probe = None
            raise ProviderError("offline", not_running_message(self.host)) from None

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None
