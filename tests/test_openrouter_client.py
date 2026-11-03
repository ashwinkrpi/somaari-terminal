"""OpenRouter client over an httpx2 MockTransport: request shape, errors, SSE streaming."""

from __future__ import annotations

import threading

import httpx2
import pytest
from generator_fakes import OPENROUTER_KEY, Recorder, completion, delta, proposal_json, sse

from somaari_terminal.ai.generator import COMMAND_SCHEMA, ProviderError
from somaari_terminal.ai.openrouter_client import OpenRouterClient, parse_sse_line
from somaari_terminal.config import AppConfig


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_KEY)


def client(recorder: Recorder, cfg: AppConfig | None = None) -> OpenRouterClient:
    return OpenRouterClient(cfg or AppConfig(), transport=recorder.transport())


def test_request_shape(key):
    rec = Recorder(completion(proposal_json()))
    reply = client(rec).complete_json("SYSTEM", "USER", 512)
    request, body = rec.requests[0], rec.bodies[0]
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {OPENROUTER_KEY}"
    assert request.headers["x-title"] == "somaari-terminal"
    assert body["model"] == "openrouter/free"
    assert body["messages"] == [
        {"role": "system", "content": "SYSTEM"},
        {"role": "user", "content": "USER"},
    ]
    assert body["max_tokens"] == 512 + 1024  # + reasoning headroom
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "command_proposal", "strict": True, "schema": COMMAND_SCHEMA},
    }
    assert body["provider"] == {"require_parameters": True}
    assert "stream" not in body
    # The free router's pick is recorded from the response.
    assert reply.model == "meta-llama/llama-3.3-70b-instruct:free"
    assert reply.text == proposal_json()


def test_model_from_config(key):
    rec = Recorder(completion(proposal_json()))
    cfg = AppConfig.model_validate({"generator": {"models": {"openrouter": "x/y:free"}}})
    client(rec, cfg).complete_json("s", "u", 64)
    assert rec.bodies[0]["model"] == "x/y:free"


@pytest.mark.parametrize(
    "status, kind",
    [
        (408, "timeout"),
        (429, "rate_limit"),
        (500, "server"),
        (502, "server"),
        (503, "server"),
        (401, "auth"),
        (402, "auth"),
        (403, "auth"),
        (400, "bad_request"),
        (404, "bad_request"),
    ],
)
def test_status_errors(key, status, kind):
    body = {"error": {"code": status, "message": "nope", "metadata": {}}}
    rec = Recorder(httpx2.Response(status, json=body))
    with pytest.raises(ProviderError) as e:
        client(rec).complete_json("s", "u", 64)
    assert e.value.kind == kind


def test_timeout_and_connection_errors(key):
    def timeout(request):
        raise httpx2.ReadTimeout("slow", request=request)

    def refuse(request):
        raise httpx2.ConnectError("refused", request=request)

    for handler, kind in ((timeout, "timeout"), (refuse, "offline")):
        c = OpenRouterClient(AppConfig(), transport=httpx2.MockTransport(handler))
        with pytest.raises(ProviderError) as e:
            c.complete_json("s", "u", 64)
        assert e.value.kind == kind


def test_error_inside_a_200(key):
    rec = Recorder({"error": {"code": 429, "message": "Rate limit exceeded"}})
    with pytest.raises(ProviderError) as e:
        client(rec).complete_json("s", "u", 64)
    assert e.value.kind == "rate_limit"


@pytest.mark.parametrize(
    "body",
    [
        completion("", finish_reason="stop"),
        completion('{"command": "ls", "expl', finish_reason="length"),  # reasoning ate the budget
        {"id": "x", "model": "m", "choices": []},
        "not json at all",
    ],
)
def test_empty_or_cut_answers_are_invalid(key, body):
    response = (
        httpx2.Response(200, text=body)
        if isinstance(body, str)
        else httpx2.Response(200, json=body)
    )
    with pytest.raises(ProviderError) as e:
        client(Recorder(response)).complete_json("s", "u", 64)
    assert e.value.kind == "invalid"


def test_key_never_in_error_messages(key):
    rec = Recorder(httpx2.Response(401, json={"error": {"code": 401, "message": OPENROUTER_KEY}}))
    with pytest.raises(ProviderError) as e:
        client(rec).complete_json("s", "u", 64)
    assert OPENROUTER_KEY not in str(e.value)


def test_no_key_sends_nothing():
    rec = Recorder(completion(proposal_json()))
    c = client(rec)
    assert c.available() == (False, "no key")
    with pytest.raises(ProviderError) as e:
        c.complete_json("s", "u", 64)
    assert e.value.kind == "unavailable" and rec.requests == []


# --- streaming ---------------------------------------------------------------------------------


def stream_response(*events) -> httpx2.Response:
    return httpx2.Response(200, content=sse(*events), headers={"content-type": "text/event-stream"})


def test_stream_parses_sse(key):
    rec = Recorder(
        stream_response(
            ": OPENROUTER PROCESSING",
            delta("Hello"),
            {"id": "g", "model": "m", "choices": [{"index": 0, "delta": {"role": "assistant"}}]},
            delta(" world"),
            "data: [DONE]",
            delta("after done is ignored"),
        )
    )
    chunks = list(client(rec).stream_text("s", "u", 100))
    assert chunks == [("qwen/qwen3-coder:free", "Hello"), ("qwen/qwen3-coder:free", " world")]
    body = rec.bodies[0]
    assert body["stream"] is True and "response_format" not in body
    assert body["max_tokens"] == 100 + 1024


def test_stream_mid_stream_error(key):
    rec = Recorder(
        stream_response(
            delta("part"),
            {
                "error": {"code": 502, "message": "provider died"},
                "choices": [{"finish_reason": "error"}],
            },
        )
    )
    it = client(rec).stream_text("s", "u", 100)
    assert next(it)[1] == "part"
    with pytest.raises(ProviderError) as e:
        next(it)
    assert e.value.kind == "server"


def test_stream_http_error_status(key):
    rec = Recorder(httpx2.Response(429, json={"error": {"code": 429, "message": "slow down"}}))
    with pytest.raises(ProviderError) as e:
        list(client(rec).stream_text("s", "u", 100))
    assert e.value.kind == "rate_limit"


def test_stream_cancel_stops_reading(key):
    cancel = threading.Event()
    rec = Recorder(stream_response(delta("a"), delta("b"), delta("c"), "data: [DONE]"))
    got = []
    for _, chunk in client(rec).stream_text("s", "u", 100, cancel):
        got.append(chunk)
        cancel.set()
    assert got == ["a"]


@pytest.mark.parametrize("line", ["", ": keep-alive", "event: ping", "id: 3"])
def test_sse_ignores_non_data_lines(line):
    assert parse_sse_line(line) is None


def test_sse_malformed_event():
    with pytest.raises(ProviderError) as e:
        parse_sse_line("data: {oops")
    assert e.value.kind == "invalid"


def test_close_is_idempotent(key):
    c = client(Recorder(completion(proposal_json())))
    c.complete_json("s", "u", 64)
    c.close()
    c.close()
