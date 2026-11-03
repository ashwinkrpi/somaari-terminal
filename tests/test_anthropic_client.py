"""Claude fallback (raw Messages API over httpx2) against an httpx2 MockTransport (no network)."""

from __future__ import annotations

import json
import threading

import httpx2
import pytest
from generator_fakes import ANTHROPIC_KEY, Recorder, proposal_json

from somaari_terminal.ai.anthropic_client import AnthropicClient
from somaari_terminal.ai.generator import COMMAND_SCHEMA, ProviderError
from somaari_terminal.config import AppConfig

SNAPSHOT = "claude-haiku-4-5-20251001"


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_KEY)


def message(text: str, stop_reason: str = "end_turn") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": SNAPSHOT,
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 50, "output_tokens": 20},
    }


def client(recorder: Recorder) -> AnthropicClient:
    return AnthropicClient(AppConfig(), transport=recorder.transport())


def test_proposal_request_and_reply(key):
    rec = Recorder(message(proposal_json("df -h", "Shows disk usage.")))
    reply = client(rec).complete_json("SYSTEM", "USER", 512)
    request, body = rec.requests[0], rec.bodies[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == ANTHROPIC_KEY
    assert request.headers["anthropic-version"] == "2023-06-01"
    assert request.headers["accept"] == "application/json"
    assert "authorization" not in request.headers
    assert body["model"] == "claude-haiku-4-5"
    assert body["max_tokens"] == 512
    assert body["system"] == "SYSTEM"
    assert body["messages"] == [{"role": "user", "content": "USER"}]
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": COMMAND_SCHEMA}}
    assert "temperature" not in body
    assert reply.model == SNAPSHOT
    assert json.loads(reply.text)["command"] == "df -h"


def test_no_retries(key):
    rec = Recorder(httpx2.Response(500, json={"type": "error", "error": {"type": "api_error"}}))
    with pytest.raises(ProviderError) as e:
        client(rec).complete_json("s", "u", 64)
    assert e.value.kind == "server"
    assert len(rec.requests) == 1  # the provider chain is the retry


def error_body(kind: str) -> dict:
    return {"type": "error", "error": {"type": kind, "message": "nope"}}


@pytest.mark.parametrize(
    "status, kind",
    [
        (429, "rate_limit"),
        (529, "server"),
        (500, "server"),
        (401, "auth"),
        (403, "auth"),
        (400, "bad_request"),
        (404, "bad_request"),
    ],
)
def test_status_errors(key, status, kind):
    rec = Recorder(httpx2.Response(status, json=error_body("x")))
    with pytest.raises(ProviderError) as e:
        client(rec).complete_json("s", "u", 64)
    assert e.value.kind == kind
    assert ANTHROPIC_KEY not in str(e.value)


def test_no_credit_is_an_account_error(key):
    body = {
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": "Your credit balance is too low to access the Anthropic API.",
        },
    }
    rec = Recorder(httpx2.Response(400, json=body))
    with pytest.raises(ProviderError) as e:
        client(rec).complete_json("s", "u", 64)
    assert e.value.kind == "auth" and "credit balance" in str(e.value)


def test_timeout_and_connection_errors(key):
    def timeout(request):
        raise httpx2.ReadTimeout("slow", request=request)

    def refuse(request):
        raise httpx2.ConnectError("refused", request=request)

    for handler, kind in ((timeout, "timeout"), (refuse, "offline")):
        c = AnthropicClient(AppConfig(), transport=httpx2.MockTransport(handler))
        with pytest.raises(ProviderError) as e:
            c.complete_json("s", "u", 64)
        assert e.value.kind == kind


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_refusal_or_cut_off_is_invalid(key, stop_reason):
    rec = Recorder(message(proposal_json(), stop_reason=stop_reason))
    with pytest.raises(ProviderError) as e:
        client(rec).complete_json("s", "u", 64)
    assert e.value.kind == "invalid"


def test_no_key_sends_nothing():
    rec = Recorder(message(proposal_json()))
    c = client(rec)
    assert c.available() == (False, "no key")
    with pytest.raises(ProviderError):
        c.complete_json("s", "u", 64)
    assert rec.requests == [] and c._client is None


def sse_events(*texts: str) -> bytes:
    events = [
        ("message_start", {"type": "message_start", "message": {**message(""), "content": []}}),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
    ]
    for t in texts:
        events.append(
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": t},
                },
            )
        )
    events += [
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 5},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()


def stream_response(*texts: str) -> httpx2.Response:
    return httpx2.Response(
        200, content=sse_events(*texts), headers={"content-type": "text/event-stream"}
    )


def test_stream_answer(key):
    rec = Recorder(stream_response("Hello", " from Claude"))
    chunks = list(client(rec).stream_text("SYSTEM", "USER", 1024))
    assert chunks == [(SNAPSHOT, "Hello"), (SNAPSHOT, " from Claude")]
    body = rec.bodies[0]
    assert body["stream"] is True and body["max_tokens"] == 1024
    assert "output_config" not in body


def test_stream_cancel(key):
    cancel = threading.Event()
    rec = Recorder(stream_response("a", "b", "c"))
    got = []
    for _, chunk in client(rec).stream_text("s", "u", 64, cancel):
        got.append(chunk)
        cancel.set()
    assert got == ["a"]


def test_stream_error_status(key):
    rec = Recorder(httpx2.Response(429, json=error_body("rate_limit_error")))
    with pytest.raises(ProviderError) as e:
        list(client(rec).stream_text("s", "u", 64))
    assert e.value.kind == "rate_limit"


@pytest.mark.parametrize(
    "body",
    [
        httpx2.Response(200, content=b"<html>proxy page</html>"),
        {"type": "message", "model": SNAPSHOT},  # no content list
        {**message(""), "content": [{"type": "thinking", "thinking": ""}]},  # no text block
    ],
)
def test_unexpected_200_is_invalid(key, body):
    with pytest.raises(ProviderError) as e:
        client(Recorder(body)).complete_json("s", "u", 64)
    assert e.value.kind == "invalid"


def test_text_blocks_are_joined_and_others_skipped(key):
    body = {
        **message(""),
        "content": [
            {"type": "thinking", "thinking": "", "signature": "x"},
            {"type": "text", "text": '{"a": '},
            {"type": "text", "text": "1}"},
        ],
    }
    assert client(Recorder(body)).complete_json("s", "u", 64).text == '{"a": 1}'


def raw_stream(*lines: str) -> httpx2.Response:
    return httpx2.Response(
        200, content="\n".join(lines).encode(), headers={"content-type": "text/event-stream"}
    )


def test_stream_skips_pings_and_other_events(key):
    start = {"type": "message_start", "message": {**message(""), "content": []}}
    thinking = {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "thinking_delta", "thinking": "hmm"},
    }
    text = {
        "type": "content_block_delta",
        "index": 1,
        "delta": {"type": "text_delta", "text": "Hi"},
    }
    rec = Recorder(
        raw_stream(
            "event: message_start",
            f"data: {json.dumps(start)}",
            "",
            "event: ping",
            'data: {"type": "ping"}',
            "",
            f"data: {json.dumps(thinking)}",
            f"data: {json.dumps(text)}",
            'data: {"type": "message_stop"}',
            f"data: {json.dumps(text)}",  # after message_stop: ignored
        )
    )
    assert list(client(rec).stream_text("s", "u", 64)) == [(SNAPSHOT, "Hi")]


@pytest.mark.parametrize(
    "error_type, kind",
    [("overloaded_error", "server"), ("rate_limit_error", "rate_limit"), ("odd_error", "server")],
)
def test_stream_error_event_mid_stream(key, error_type, kind):
    rec = Recorder(
        raw_stream(
            f"data: {json.dumps({'type': 'message_start', 'message': message('')})}",
            'data: {"type": "content_block_delta", "index": 0,'
            ' "delta": {"type": "text_delta", "text": "par"}}',
            "event: error",
            f"data: {json.dumps(error_body(error_type))}",
        )
    )
    got = []
    with pytest.raises(ProviderError) as e:
        for _, chunk in client(rec).stream_text("s", "u", 64):
            got.append(chunk)
    assert got == ["par"] and e.value.kind == kind and "nope" in str(e.value)


def test_stream_malformed_event_is_invalid(key):
    with pytest.raises(ProviderError) as e:
        list(client(Recorder(raw_stream("data: {not json"))).stream_text("s", "u", 64))
    assert e.value.kind == "invalid"


def test_stream_without_message_start_uses_configured_model(key):
    text = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "x"}}
    rec = Recorder(raw_stream(f"data: {json.dumps(text)}"))
    assert list(client(rec).stream_text("s", "u", 64)) == [("claude-haiku-4-5", "x")]


def test_stream_timeout_and_connection_errors(key):
    def timeout(request):
        raise httpx2.ReadTimeout("slow", request=request)

    def refuse(request):
        raise httpx2.ConnectError("refused", request=request)

    for handler, kind in ((timeout, "timeout"), (refuse, "offline")):
        c = AnthropicClient(AppConfig(), transport=httpx2.MockTransport(handler))
        with pytest.raises(ProviderError) as e:
            list(c.stream_text("s", "u", 64))
        assert e.value.kind == kind


def test_close_drops_the_http_client(key):
    c = client(Recorder(message(proposal_json())))
    c.complete_json("s", "u", 64)
    assert c._client is not None
    c.close()
    assert c._client is None
