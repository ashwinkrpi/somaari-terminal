import json

import pytest
from jev_fakes import TEST_KEY, FakeClassifier, decision

from somaari_ai import router
from somaari_ai.ai import decision_log
from somaari_ai.ai.jev_client import (
    JevAuthError,
    JevBadResponse,
    JevOffline,
    JevRateLimited,
    JevUnavailable,
)
from somaari_ai.ai.jev_questions import ACT_THRESHOLD, ASK_THRESHOLD, QUESTIONS_VERSION
from somaari_ai.config import AppConfig
from somaari_ai.models import Gate, Intent
from somaari_ai.openers import AppRegistry
from somaari_ai.router import OutcomeKind
from somaari_ai.session import Session

KEY_ENV = {"TYPESAFE_API_KEY": TEST_KEY}


@pytest.fixture
def session(isolated_home):
    return Session.create(cwd=isolated_home, base_env={"HOME": str(isolated_home)})


@pytest.fixture
def apps():
    return AppRegistry({"vs code": "code"}, data_dirs=[], which=lambda n: None)


def run(text, session, apps, client, cfg=None, env=KEY_ENV):
    return router.route(text, session, cfg or AppConfig(), apps, client, env=env)


# --- order: builtins → detector → Jev ----------------------------------------------------------


def test_builtin_first(session, apps):
    client = FakeClassifier(decision())
    out = run("cd /", session, apps, client)
    assert out.kind is OutcomeKind.BUILTIN and out.builtin is not None
    assert client.states == []


def test_detector_second(session, apps):
    client = FakeClassifier(decision())
    out = run("search raspberry pi 5 projects", session, apps, client)
    assert out.kind is OutcomeKind.DECISION
    assert out.decision.source == "detector"
    assert client.states == []


def test_jev_only_when_detector_declines(session, apps):
    client = FakeClassifier(decision("web_search", 0.93))
    out = run("find Raspberry Pi Python tutorials", session, apps, client)
    assert out.kind is OutcomeKind.AI
    assert client.states[0]["request"] == "find Raspberry Pi Python tutorials"
    assert client.states[0]["current_folder"] == "home"


# --- mapping and gates -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label, intent",
    [
        ("shell_request", Intent.SHELL),
        ("open_file", Intent.FILE),
        ("open_directory", Intent.DIRECTORY),
        ("open_application", Intent.APPLICATION),
        ("web_search", Intent.WEB_SEARCH),
        ("ask_ai", Intent.ASK_AI),
        ("help", Intent.HELP),
        ("unknown", Intent.UNKNOWN),
    ],
)
def test_every_option_maps(label, intent):
    out = router.route_ai("x", {}, FakeClassifier(decision(label, 0.9)), AppConfig())
    assert out.ai.intent is intent and out.ai.jev_intent == label


@pytest.mark.parametrize(
    "confidence, gate",
    [
        (1.0, Gate.ACT),
        (ACT_THRESHOLD, Gate.ACT),
        (ACT_THRESHOLD - 0.01, Gate.CHOOSE),
        (ASK_THRESHOLD, Gate.CHOOSE),
        (ASK_THRESHOLD - 0.01, Gate.UNSURE),
        (0.0, Gate.UNSURE),
    ],
)
def test_confidence_gates(confidence, gate):
    out = router.route_ai("x", {}, FakeClassifier(decision("web_search", confidence)), AppConfig())
    assert out.ai.gate is gate
    # Only a confident answer becomes something to carry out.
    assert (out.decision is not None) is (gate is Gate.ACT)


def test_config_thresholds_used():
    cfg = AppConfig.model_validate({"router": {"act_threshold": 0.95, "ask_threshold": 0.9}})
    out = router.route_ai("x", {}, FakeClassifier(decision("web_search", 0.93)), cfg)
    assert out.ai.gate is Gate.CHOOSE


def test_alternatives_ranked():
    out = router.route_ai("x", {}, FakeClassifier(decision("ask_ai", 0.8, p=0.6)), AppConfig())
    assert out.ai.alternatives[0] == ("ask_ai", 0.6)
    probs = [p for _, p in out.ai.alternatives]
    assert probs == sorted(probs, reverse=True)


# --- what can be carried out now ---------------------------------------------------------------


def test_web_search_uses_raw_text_as_query():
    out = router.route_ai(
        "find Raspberry Pi Python tutorials", {}, FakeClassifier(decision()), AppConfig()
    )
    assert out.decision.intent is Intent.WEB_SEARCH
    assert out.decision.source == "jev"
    assert out.decision.search_query == "find Raspberry Pi Python tutorials"
    assert out.decision.confidence == 0.93


def test_web_search_uses_deterministic_extractor():
    out = router.route_ai("look up gpio pinout", {}, FakeClassifier(decision()), AppConfig())
    assert out.decision.search_query == "gpio pinout"


@pytest.mark.parametrize(
    "label", ["shell_request", "open_file", "open_directory", "open_application"]
)
def test_non_trivial_intents_are_display_only(label):
    out = router.route_ai("rm everything", {}, FakeClassifier(decision(label, 0.99)), AppConfig())
    assert out.ai.gate is Gate.ACT
    assert out.decision is None  # never falls back to running the raw text


@pytest.mark.parametrize("label", ["help", "ask_ai", "unknown"])
def test_simple_intents_get_a_decision(label):
    out = router.route_ai("x", {}, FakeClassifier(decision(label, 0.9)), AppConfig())
    assert out.decision.intent is router.JEV_TO_INTENT[label]


# --- offline / errors --------------------------------------------------------------------------


def test_no_key_no_call(session, apps):
    client = FakeClassifier(decision())
    out = run("find Raspberry Pi Python tutorials", session, apps, client, env={})
    assert out.kind is OutcomeKind.UNAVAILABLE
    assert out.message == "AI routing unavailable — type a command, path or URL."
    assert out.error_kind == "no key"
    assert client.states == []


@pytest.mark.parametrize(
    "overrides", [{"router": {"ai_routing": False}}, {"privacy": {"allow_cloud": False}}]
)
def test_disabled_no_call(session, apps, overrides):
    client = FakeClassifier(decision())
    out = run("what is using my RAM?", session, apps, client, AppConfig.model_validate(overrides))
    assert out.kind is OutcomeKind.UNAVAILABLE and client.states == []


def test_deterministic_paths_work_without_key(session, apps):
    out = run("search pi", session, apps, FakeClassifier(JevOffline("x")), env={})
    assert out.kind is OutcomeKind.DECISION


@pytest.mark.parametrize(
    "error", [JevOffline("down"), JevAuthError("401"), JevRateLimited("429"), JevUnavailable("x")]
)
def test_service_errors_are_unavailable(error):
    out = router.route_ai("x", {}, FakeClassifier(error), AppConfig())
    assert out.kind is OutcomeKind.UNAVAILABLE
    assert out.message == router.UNAVAILABLE_MESSAGE
    assert out.error_kind == error.kind


def test_bad_response_is_router_error():
    out = router.route_ai("x", {}, FakeClassifier(JevBadResponse("junk")), AppConfig())
    assert out.kind is OutcomeKind.ERROR
    assert out.message == "Router error: invalid decision received."
    assert out.decision is None


# --- display -----------------------------------------------------------------------------------


def test_format_decision():
    out = router.route_ai("x", {}, FakeClassifier(decision("web_search", 0.93)), AppConfig())
    assert router.format_decision(out.ai) == "[AI] intent: web_search · confidence 0.93"


def test_format_decision_flags_risk():
    out = router.route_ai(
        "delete all temporary files",
        {},
        FakeClassifier(decision("shell_request", 0.9, risk=0.88)),
        AppConfig(),
    )
    assert router.format_decision(out.ai).endswith("· may change system state (0.88)")


def test_format_choices_skips_unknown():
    out = router.route_ai("x", {}, FakeClassifier(decision("unknown", 0.3, p=0.5)), AppConfig())
    text = router.format_choices(out.ai)
    assert text.startswith("Did you mean: 1) ")
    assert "none of these" not in text and text.count(")") == 3


# --- decision log ------------------------------------------------------------------------------


def test_decisions_logged_redacted(tmp_path):
    path = decision_log.setup_decision_log(AppConfig(), tmp_path)
    secret = "sk-ant-" + "a" * 30
    router.route_ai(f"summarize {secret}", {}, FakeClassifier(decision("ask_ai", 0.8)), AppConfig())
    router.route_ai("x", {}, FakeClassifier(JevOffline("down")), AppConfig())
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert secret not in path.read_text()
    first = lines[0]
    assert first["input"] == "summarize [REDACTED]"
    assert first["answer"] == "ask_ai" and first["confidence"] == 0.8
    assert first["gate"] == "act" and first["latency_ms"] == 120
    assert first["questions_version"] == QUESTIONS_VERSION
    assert set(first["probabilities"]) == set(router.JEV_TO_INTENT)
    expected = {"model", "request_id", "destructive_risk", "act_threshold", "ask_threshold"}
    assert expected <= set(first)
    assert lines[1]["error"] == "offline"


def test_decision_log_can_be_disabled(tmp_path):
    cfg = AppConfig.model_validate({"jev": {"log_decisions": False}})
    assert decision_log.setup_decision_log(cfg, tmp_path) is None
    router.route_ai("x", {}, FakeClassifier(decision()), cfg)
    assert not (tmp_path / decision_log.FILENAME).exists()


def test_decision_log_stays_out_of_app_log(tmp_path):
    from somaari_ai.logging_setup import LOG_FILENAME, setup_logging

    setup_logging(AppConfig(), tmp_path)
    decision_log.setup_decision_log(AppConfig(), tmp_path)
    router.route_ai("hello", {}, FakeClassifier(decision()), AppConfig())
    assert "questions_version" not in (tmp_path / LOG_FILENAME).read_text()
