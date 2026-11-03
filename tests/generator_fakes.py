"""Scripted generator providers for tests: no network, records every call."""

from __future__ import annotations

import json
import threading

import httpx2

from somaari_terminal.ai.generator import Generator, ProviderError, Reply
from somaari_terminal.config import AppConfig

OPENROUTER_KEY = "sk-or-v1-" + "t" * 32
ANTHROPIC_KEY = "sk-ant-api03-" + "t" * 32


def proposal_json(command: str = "ls -la", explanation: str = "Lists the files here.") -> str:
    return json.dumps({"command": command, "explanation": explanation})


class FakeProvider:
    """`replies`: queue for complete_json — a JSON string, a Reply, or an exception to raise.
    `chunks`: what stream_text yields (a list of strings, or an exception; an exception inside
    the list is raised after the chunks before it). The last queued reply repeats.
    """

    def __init__(
        self,
        name: str,
        replies=None,
        chunks=None,
        model: str | None = None,
        ok: bool = True,
        reason: str = "no key",
    ):
        self.name = name
        self.replies = list(replies or [proposal_json()])
        self.chunks = chunks if chunks is not None else ["Hello ", "there."]
        self.model = model or f"{name}/test-model"
        self.ok, self.reason = ok, reason
        self.calls: list[dict] = []
        self.stream_calls: list[dict] = []
        self.release: threading.Event | None = None  # set by tests to make a call wait
        self.closed = False

    def available(self):
        return (True, "ok") if self.ok else (False, self.reason)

    def complete_json(self, system, user, max_tokens):
        self.calls.append({"system": system, "user": user, "max_tokens": max_tokens})
        if self.release is not None:
            self.release.wait(5)
        item = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, Reply):
            return item
        return Reply(text=item, model=self.model)

    def stream_text(self, system, user, max_tokens, cancel=None):
        self.stream_calls.append({"system": system, "user": user, "max_tokens": max_tokens})
        if isinstance(self.chunks, Exception):
            raise self.chunks
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            if self.release is not None:
                self.release.wait(5)
            if cancel is not None and cancel.is_set():
                return
            yield self.model, chunk

    def close(self):
        self.closed = True


def fake_generator(cfg: AppConfig | None = None, **providers: FakeProvider) -> Generator:
    """A real Generator over fake providers (default: openrouter + anthropic, both working)."""
    if not providers:
        providers = {
            "openrouter": FakeProvider("openrouter"),
            "anthropic": FakeProvider("anthropic"),
        }
    return Generator(cfg or AppConfig(), providers=providers)


def err(kind: str, message: str = "") -> ProviderError:
    return ProviderError(kind, message or kind)  # type: ignore[arg-type]


class Recorder:
    """httpx2 MockTransport handler: queued responses (the last repeats), requests kept."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, httpx2.Response):
            return item
        return httpx2.Response(200, json=item)

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(r.content) if r.content else {} for r in self.requests]

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self)


def never_called(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f"unexpected request to {request.url}")


def completion(content: str, model: str = "meta-llama/llama-3.3-70b-instruct:free", **extra):
    """An OpenRouter chat completion body."""
    choice = {"index": 0, "message": {"role": "assistant", "content": content}}
    choice["finish_reason"] = extra.pop("finish_reason", "stop")
    return {"id": "gen-1", "model": model, "choices": [choice], **extra}


def sse(*events: dict | str) -> bytes:
    """An SSE body: dicts become `data: {json}` events, strings are sent as-is."""
    lines = []
    for e in events:
        lines.append(e if isinstance(e, str) else "data: " + json.dumps(e))
        lines.append("")
    return ("\n".join(lines) + "\n").encode()


def delta(text: str, model: str = "qwen/qwen3-coder:free") -> dict:
    return {"id": "gen-2", "model": model, "choices": [{"index": 0, "delta": {"content": text}}]}
