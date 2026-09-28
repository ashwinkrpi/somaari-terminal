"""JevClient against the real SDK with a mock HTTP transport — no network, no live calls."""

from __future__ import annotations

import httpx2
import pytest
from jev_fakes import TEST_KEY, Recorder, api_body

from somaari_ai.ai.jev_client import (
    JevAuthError,
    JevBadResponse,
    JevClient,
    JevDecision,
    JevOffline,
    JevRateLimited,
    JevUnavailable,
    jev_available,
)
from somaari_ai.ai.jev_questions import JEV_INTENTS
from somaari_ai.config import AppConfig

STATE = {"request": "find Raspberry Pi Python tutorials"}


@pytest.fixture
def cfg():
    # No retries/backoff so failure tests stay fast.
    return AppConfig.model_validate({"jev": {"max_retries": 0}})


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)


def client_for(cfg, *responses) -> tuple[JevClient, Recorder]:
    rec = Recorder(*responses)
    return JevClient(cfg, transport=rec.transport()), rec


def test_classify_parses_answers(cfg, with_key):
    client, rec = client_for(cfg, api_body("web_search", 0.93, 0.04))
    result = client.classify(STATE)
    assert isinstance(result, JevDecision)
    assert result.intent == "web_search"
    assert result.confidence == 0.93
    assert result.destructive_risk == 0.04
    assert result.model == "jev-1.13.0"
    assert result.request_id == "req-1"
    assert result.input_tokens == 700
    assert set(result.probabilities) == set(JEV_INTENTS)
    assert result.ranked()[0][0] == "web_search"


def test_one_request_with_both_questions(cfg, with_key):
    client, rec = client_for(cfg, api_body())
    client.classify(STATE)
    assert len(rec.requests) == 1
    body = rec.bodies[0]
    assert body["state"] == STATE
    assert body["model"] == "jev-latest"
    assert body["questions"]["intent"]["type"] == "choice"
    assert list(body["questions"]["intent"]["criteria"]) == list(JEV_INTENTS)
    assert body["questions"]["destructive"]["type"] == "noul"
    assert rec.requests[0].headers["authorization"] == f"Bearer {TEST_KEY}"


def test_model_from_config(with_key):
    cfg = AppConfig.model_validate({"jev": {"model": "jev-1.13.0", "max_retries": 0}})
    client, rec = client_for(cfg, api_body())
    client.classify(STATE)
    assert rec.bodies[0]["model"] == "jev-1.13.0"


def test_client_reused_between_calls(cfg, with_key):
    client, rec = client_for(cfg, api_body())
    client.classify(STATE)
    first = client._client
    client.classify(STATE)
    assert client._client is first and len(rec.requests) == 2
    client.close()
    assert client._client is None


@pytest.mark.parametrize(
    "response, error",
    [
        (httpx2.Response(401, json={"detail": "bad key"}), JevAuthError),
        (httpx2.Response(403, json={"detail": "denied"}), JevAuthError),
        (httpx2.Response(429, json={"detail": "slow down"}), JevRateLimited),
        (httpx2.Response(500, json={"detail": "oops"}), JevOffline),
        (httpx2.Response(503, text="unavailable"), JevOffline),
        (httpx2.Response(422, json={"detail": "bad question"}), JevBadResponse),
        (httpx2.ConnectError("network unreachable"), JevOffline),
        (httpx2.ReadTimeout("timed out"), JevOffline),
    ],
)
def test_errors_map_to_clean_types(cfg, with_key, response, error):
    client, _ = client_for(cfg, response)
    with pytest.raises(error):
        client.classify(STATE)


def test_retries_follow_config(with_key):
    cfg = AppConfig.model_validate({"jev": {"max_retries": 1}})
    client, rec = client_for(cfg, httpx2.Response(503, text="busy"), api_body())
    assert client.classify(STATE).intent == "web_search"
    assert len(rec.requests) == 2  # initial attempt + one retry


@pytest.mark.parametrize(
    "body",
    [
        {"model": "jev-1.13.0", "answers": {}, "usage": {}},  # answers missing
        {"model": "jev-1.13.0", "answers": {"intent": {"type": "noul", "noul": 0.5}}},
        # Jev picked something we never offered.
        {
            **api_body(),
            "answers": {
                **api_body()["answers"],
                "intent": {
                    "type": "choice",
                    "choice": "reboot_now",
                    "confidence": 0.9,
                    "probabilities": {"reboot_now": 1.0},
                },
            },
        },
    ],
)
def test_bad_responses(cfg, with_key, body):
    client, _ = client_for(cfg, body)
    with pytest.raises(JevBadResponse):
        client.classify(STATE)


def test_malformed_json_is_bad_response(cfg, with_key):
    client, _ = client_for(cfg, httpx2.Response(200, text="not json"))
    with pytest.raises(JevBadResponse):
        client.classify(STATE)


def test_no_key_is_unavailable_without_request(cfg):
    client, rec = client_for(cfg, api_body())
    with pytest.raises(JevUnavailable):
        client.classify(STATE)
    assert rec.requests == []


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"router": {"ai_routing": False}}, "disabled"),
        ({"jev": {"enabled": False}}, "disabled"),
        ({"privacy": {"allow_cloud": False}}, "cloud off"),
    ],
)
def test_config_can_turn_jev_off(with_key, overrides, reason):
    cfg = AppConfig.model_validate(overrides)
    assert jev_available(cfg) == (False, reason)
    client, rec = client_for(cfg, api_body())
    with pytest.raises(JevUnavailable):
        client.classify(STATE)
    assert rec.requests == []


def test_available_checks_env_only():
    cfg = AppConfig()
    assert jev_available(cfg, {}) == (False, "no key")
    assert jev_available(cfg, {"TYPESAFE_API_KEY": "  "}) == (False, "no key")
    assert jev_available(cfg, {"TYPESAFE_API_KEY": TEST_KEY}) == (True, "ok")


def test_malformed_key_is_auth_error(cfg, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "has space inside")
    client, rec = client_for(cfg, api_body())
    with pytest.raises(JevAuthError) as exc:
        client.classify(STATE)
    assert "has space inside" not in str(exc.value)
    assert rec.requests == []


def test_key_never_in_error_text(cfg, with_key):
    client, _ = client_for(cfg, httpx2.Response(401, json={"detail": f"bad key {TEST_KEY}"}))
    with pytest.raises(JevAuthError) as exc:
        client.classify(STATE)
    assert TEST_KEY not in str(exc.value)
