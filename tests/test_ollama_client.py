"""Optional Ollama provider: never contacted when disabled; detected, never started."""

from __future__ import annotations

import json

import httpx2
import pytest
from generator_fakes import Recorder, never_called, proposal_json

from somaari_terminal.ai.generator import COMMAND_SCHEMA, ProviderError
from somaari_terminal.ai.ollama_client import PROBE_CACHE_S, OllamaClient
from somaari_terminal.config import AppConfig

ENABLED = AppConfig.model_validate({"ollama": {"enabled": True}})


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_disabled_never_connects():
    c = OllamaClient(AppConfig(), transport=httpx2.MockTransport(never_called))
    assert c.available() == (False, "off")
    with pytest.raises(ProviderError) as e:
        c.complete_json("s", "u", 64)
    assert e.value.kind == "unavailable"
    with pytest.raises(ProviderError):
        list(c.stream_text("s", "u", 64))
    assert c._client is None


def test_probe_is_cached_and_only_reads():
    clock = Clock()
    rec = Recorder({"version": "0.6.0"})
    c = OllamaClient(ENABLED, transport=rec.transport(), clock=clock)
    assert c.available() == (True, "ok")
    assert c.available() == (True, "ok")
    assert [(r.method, r.url.path) for r in rec.requests] == [("GET", "/api/version")]
    clock.now += PROBE_CACHE_S + 1
    c.available()
    assert len(rec.requests) == 2
    # Only reads: never /api/pull, /api/create or anything that starts or installs things.
    assert {r.url.path for r in rec.requests} == {"/api/version"}


def test_not_running():
    def refuse(request):
        raise httpx2.ConnectError("refused", request=request)

    c = OllamaClient(ENABLED, transport=httpx2.MockTransport(refuse))
    assert c.available() == (False, "Ollama not running (http://localhost:11434).")


def test_proposal_request():
    rec = Recorder(
        {"model": "qwen2.5-coder:3b", "message": {"content": proposal_json()}, "done": True}
    )
    reply = OllamaClient(ENABLED, transport=rec.transport()).complete_json("S", "U", 256)
    body = rec.bodies[0]
    assert rec.requests[0].url.path == "/api/chat"
    assert body["model"] == "qwen2.5-coder:3b" and body["stream"] is False
    assert body["format"] == COMMAND_SCHEMA
    assert body["options"] == {"num_predict": 256}
    assert reply.model == "qwen2.5-coder:3b" and reply.text == proposal_json()


def test_missing_model_is_not_pulled():
    rec = Recorder(httpx2.Response(404, json={"error": "model 'qwen2.5-coder:3b' not found"}))
    with pytest.raises(ProviderError) as e:
        OllamaClient(ENABLED, transport=rec.transport()).complete_json("s", "u", 64)
    assert e.value.kind == "unavailable"
    assert str(e.value) == "model qwen2.5-coder:3b not installed in Ollama"
    assert [r.url.path for r in rec.requests] == ["/api/chat"]


def test_stream_answer():
    lines = [
        {"model": "m", "message": {"content": "Hi"}, "done": False},
        {"model": "m", "message": {"content": " there"}, "done": False},
        {"model": "m", "message": {"content": ""}, "done": True},
    ]
    body = "\n".join(json.dumps(x) for x in lines).encode()
    rec = Recorder(httpx2.Response(200, content=body))
    chunks = list(OllamaClient(ENABLED, transport=rec.transport()).stream_text("s", "u", 64))
    assert chunks == [("m", "Hi"), ("m", " there")]
    assert rec.bodies[0]["stream"] is True
