import json

import pytest
from jev_fakes import TEST_KEY, FakeClassifier, decision, target

from somaari_terminal import router
from somaari_terminal.ai import decision_log
from somaari_terminal.ai.jev_client import (
    JevAuthError,
    JevBadResponse,
    JevOffline,
    JevRateLimited,
    JevUnavailable,
)
from somaari_terminal.ai.jev_questions import ACT_THRESHOLD, ASK_THRESHOLD, QUESTIONS_VERSION
from somaari_terminal.config import AppConfig
from somaari_terminal.models import Gate, Intent
from somaari_terminal.openers import AppRegistry
from somaari_terminal.router import OutcomeKind
from somaari_terminal.session import Session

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
    "label", ["shell_request", "ask_ai", "open_file", "open_directory", "open_application"]
)
def test_intents_needing_the_generator_or_a_target_get_no_decision(label):
    # Stage 8: shell_request/ask_ai go to the generator (started by the GUI), open_* to target
    # resolution; the raw text never becomes a command.
    out = router.route_ai("rm everything", {}, FakeClassifier(decision(label, 0.99)), AppConfig())
    assert out.ai.gate is Gate.ACT
    assert out.decision is None
    assert out.no_generator is False


@pytest.mark.parametrize("label", ["shell_request", "ask_ai"])
def test_no_generator_available(label):
    out = router.route_ai(
        "what is using my RAM?",
        {},
        FakeClassifier(decision(label, 0.95)),
        AppConfig(),
        generator_ok=False,
    )
    assert out.kind is OutcomeKind.AI and out.no_generator
    assert out.note == "No AI generator available."
    assert out.decision is None


def test_no_generator_does_not_affect_other_intents():
    out = router.route_ai("x", {}, FakeClassifier(decision()), AppConfig(), generator_ok=False)
    assert not out.no_generator and out.decision.intent is Intent.WEB_SEARCH


def test_no_generator_below_act_is_just_the_chooser():
    jev = FakeClassifier(decision("shell_request", 0.6, p=0.6))
    out = router.route_ai("x", {}, jev, AppConfig(), generator_ok=False)
    assert out.ai.gate is Gate.CHOOSE and not out.no_generator
    actions = [o.action for o in router.chooser_options(out.ai, generator_ok=False)]
    assert "generate" not in actions and "ask" not in actions
    with_gen = router.chooser_options(out.ai)
    assert with_gen[0].action == "generate" and with_gen[0].label.endswith("(60%)")


@pytest.mark.parametrize("label", ["help", "unknown"])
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


def test_decision_block_shows_percent_and_query():
    out = router.route_ai(
        "search for pi cases", {}, FakeClassifier(decision("web_search", 0.93)), AppConfig()
    )
    assert router.decision_lines(out.ai, out) == [
        "[AI] intent: web_search · 93%",
        "     query: pi cases",
    ]
    assert router.decision_lines(out.ai, out, full=False) == ["[AI] web search 93% → pi cases"]


def test_decision_block_flags_risk():
    out = router.route_ai(
        "delete all temporary files",
        {},
        FakeClassifier(decision("shell_request", 0.9, risk=0.88)),
        AppConfig(),
    )
    assert router.decision_lines(out.ai, out) == [
        "[AI] intent: shell_request · 90%",
        "     may change system state · 88%",
    ]
    compact = router.decision_lines(out.ai, out, full=False)
    assert compact == ["[AI] run a command 90% · may change system state"]


def test_decision_block_marks_unsure():
    out = router.route_ai("x", {}, FakeClassifier(decision("ask_ai", 0.3, p=0.4)), AppConfig())
    assert router.decision_lines(out.ai, out) == ["[AI] intent: ask_ai · 30% · not sure"]
    assert router.decision_lines(out.ai, out, full=False) == ["[AI] ask AI 30% · not sure"]


def test_chooser_options_ranked_by_jev_cancel_last():
    out = router.route_ai("x", {}, FakeClassifier(decision("web_search", 0.6, p=0.6)), AppConfig())
    options = router.chooser_options(out.ai)
    assert options[0].action == "search" and options[0].label == "Web search (60%)"
    assert options[-1].action == "cancel" and options[-1].label == "Cancel"
    actions = [o.action for o in options]
    assert "url" not in actions and "app" not in actions  # nothing named one
    assert set(actions) == {"search", "generate", "file", "ask", "shell", "cancel"}


def test_chooser_offers_url_and_app_only_when_named():
    out = router.route_ai("x", {}, FakeClassifier(decision("unknown", 0.3, p=0.5)), AppConfig())
    options = router.chooser_options(out.ai, url="https://github.com", app="Firefox")
    by_action = {o.action: o for o in options}
    assert by_action["url"].label == "Open URL https://github.com"
    assert by_action["url"].arg == "https://github.com"
    assert by_action["app"].label.startswith("Launch Firefox") and by_action["app"].arg == "Firefox"


def test_chooser_without_jev_answer():
    options = router.chooser_options(None, generator_ok=False)
    assert [o.action for o in options] == ["search", "file", "shell", "cancel"]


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
    from somaari_terminal.logging_setup import LOG_FILENAME, setup_logging

    setup_logging(AppConfig(), tmp_path)
    decision_log.setup_decision_log(AppConfig(), tmp_path)
    router.route_ai("hello", {}, FakeClassifier(decision()), AppConfig())
    assert "questions_version" not in (tmp_path / LOG_FILENAME).read_text()


# --- target resolution (Stage 7) ---------------------------------------------------------------


@pytest.fixture
def project(isolated_home):
    p = isolated_home / "proj"
    p.mkdir()
    (p / "README.md").write_text("hi")
    (p / "main.py").write_text("print()")
    return p


def gatherer_for(cwd, apps=None, cfg=None):
    apps = apps or AppRegistry({}, data_dirs=[], which=lambda n: None)
    return router.make_gatherer(cwd, {"HOME": str(cwd.parent)}, cfg or AppConfig(), apps)


def test_open_file_resolves_to_candidate_path(project):
    client = FakeClassifier(decision("open_file", 0.95), target("c02"))
    state = {"request": "open the README", "current_folder": "proj"}
    out = router.route_ai("open the README", state, client, AppConfig(), gatherer_for(project))
    assert out.decision.intent is Intent.FILE
    assert out.decision.target == str(project / "README.md")
    assert out.decision.source == "jev"
    assert out.target.choice == "c02" and out.choices == ()
    assert out.target_label.startswith("README.md — ")
    sent = client.target_states[0]
    assert sent["request"] == "open the README" and sent["current_folder"] == "proj"
    assert set(sent["candidates"]) == {"c01", "c02"}
    assert str(project) not in json.dumps(sent)


@pytest.mark.parametrize(
    "spec",
    [
        target("none", 0.9, exists=0.1),  # "none of these" wins
        target("c02", 0.4, exists=0.9, p=0.6),  # not confident
        target("c02", 0.95, exists=0.2),  # picks one but says nothing fits
    ],
)
def test_unsure_target_gives_choices(project, spec):
    client = FakeClassifier(decision("open_file", 0.95), spec)
    out = router.route_ai("open the thing", {}, client, AppConfig(), gatherer_for(project))
    assert out.decision is None
    assert 1 <= len(out.choices) <= router.MAX_CHOICES
    assert all(c.id != "none" for c in out.choices)
    if spec["choice"] != "none":
        assert out.choices[0].id == spec["choice"]  # ranked by Jev's probabilities


def test_at_most_five_choices(isolated_home):
    many = isolated_home / "many"
    many.mkdir()
    for i in range(9):
        (many / f"f{i}.txt").write_text("x")
    client = FakeClassifier(decision("open_file", 0.95), target("none", 0.9, exists=0.1))
    out = router.route_ai("open it", {}, client, AppConfig(), gatherer_for(many))
    assert len(out.choices) == 5


def test_no_candidates_no_second_call(isolated_home):
    empty = isolated_home / "empty"
    empty.mkdir()
    cfg = AppConfig.model_validate({"candidates": {"recent_dirs": []}})
    client = FakeClassifier(decision("open_file", 0.95), target("c01"))
    out = router.route_ai("open the README", {}, client, cfg, gatherer_for(empty, cfg=cfg))
    assert out.note == router.NO_CANDIDATES_MESSAGE
    assert out.decision is None and client.target_states == []


def test_open_application_uses_registry_name(project):
    apps = AppRegistry({"vs code": "code"}, data_dirs=[], which=lambda n: f"/usr/bin/{n}")
    client = FakeClassifier(decision("open_application", 0.95), target("c01"))
    out = router.route_ai("open vs code", {}, client, AppConfig(), gatherer_for(project, apps))
    assert out.decision.intent is Intent.APPLICATION
    assert out.decision.application == "vs code"


def test_open_directory(project):
    (project / "docs").mkdir()
    client = FakeClassifier(decision("open_directory", 0.95), target("c01"))
    out = router.route_ai("open the docs folder", {}, client, AppConfig(), gatherer_for(project))
    assert out.decision.intent is Intent.DIRECTORY
    assert out.decision.target == str(project / "docs")


def test_unknown_target_id_never_opens(project):
    client = FakeClassifier(decision("open_file", 0.95), target("c99"))
    out = router.route_ai("open x", {}, client, AppConfig(), gatherer_for(project))
    assert out.kind is OutcomeKind.ERROR and out.decision is None and out.choices == ()


def test_target_request_offline(project):
    client = FakeClassifier(decision("open_file", 0.95), JevOffline("down"))
    out = router.route_ai("open x", {}, client, AppConfig(), gatherer_for(project))
    assert out.kind is OutcomeKind.UNAVAILABLE


def test_unconfident_intent_skips_targets(project):
    client = FakeClassifier(decision("open_file", 0.6), target("c01"))
    out = router.route_ai("open x", {}, client, AppConfig(), gatherer_for(project))
    assert out.ai.gate is Gate.CHOOSE and client.target_states == []


def test_target_logged_without_labels(project, tmp_path):
    path = decision_log.setup_decision_log(AppConfig(), tmp_path)
    client = FakeClassifier(decision("open_file", 0.95), target("c02"))
    router.route_ai("open the README", {}, client, AppConfig(), gatherer_for(project))
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [line["kind"] for line in lines] == ["intent", "target"]
    t = lines[1]
    assert t["answer"] == "c02" and t["answer_kind"] == "file" and t["opened"] is True
    assert t["n_candidates"] == 2 and t["exists"] == 0.95
    assert "README.md" not in json.dumps(t["answer"]) and str(project) not in path.read_text()


def test_full_route_uses_session_cwd(project, apps):
    session = Session.create(cwd=project, base_env={"HOME": str(project.parent)})
    client = FakeClassifier(decision("open_file", 0.95), target("c02"))
    out = router.route("open the README", session, AppConfig(), apps, client, env=KEY_ENV)
    assert out.decision.target == str(project / "README.md")


# --- generator display ---------------------------------------------------------------------------


def proposal(**kw):
    from somaari_terminal.ai.generator import Proposal

    fields = {
        "command": "ps aux --sort=-%mem | head",
        "explanation": "Shows the top memory users.",
        "cannot": False,
        "provider": "openrouter",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
        "latency_ms": 900,
    }
    return Proposal(**{**fields, **kw})


def test_format_proposal_names_provider_and_model():
    assert router.format_proposal(proposal()) == (
        "[AI via openrouter · meta-llama/llama-3.3-70b-instruct:free] proposed: "
        "ps aux --sort=-%mem | head — Shows the top memory users."
    )


def test_format_cannot():
    p = proposal(command="", explanation="cannot: which file?", cannot=True, provider="anthropic")
    assert router.format_proposal(p).endswith("] cannot: which file?")
    p2 = proposal(command="", explanation="No idea", cannot=True)
    assert router.format_proposal(p2).endswith("] cannot: No idea")


def test_risk_hint_threshold():
    from somaari_terminal.ai.jev_questions import DESTRUCTIVE_RISK_THRESHOLD

    low = router.route_ai(
        "x", {}, FakeClassifier(decision("shell_request", 0.9, risk=0.1)), AppConfig()
    )
    high = router.route_ai(
        "x",
        {},
        FakeClassifier(decision("shell_request", 0.9, risk=DESTRUCTIVE_RISK_THRESHOLD)),
        AppConfig(),
    )
    assert router.risk_hint(low.ai) is False and router.risk_hint(high.ai) is True


HOOK = (
    "https://api.cloudflare.com/client/v4/pages/webhooks/deploy_hooks/"
    "ae2e4265-67e8-4532-a462-e5567530fa0c"
)


@pytest.mark.parametrize(
    "text",
    [
        f"! gh secret set {HOOK} -R me/repo",  # `!` is not a program: would have gone to Jev
        "set my key to sk-or-v1-0123456789abcdef0123 please",
        "post a message to https://hooks.slack.com/services/T000/B000/XyZ123abc",
    ],
)
def test_text_with_a_secret_never_reaches_jev(text, session, apps):
    client = FakeClassifier(decision("shell_request", 0.97))
    out = run(text, session, apps, client)
    assert out.kind is OutcomeKind.SECRET and out.message == router.SECRET_MESSAGE
    assert client.states == []


def test_secret_guard_passes_ordinary_text():
    assert router.secret_guard("show me the biggest files in downloads") is None
    assert router.secret_guard("open https://example.com/docs/hooks") is None


def test_shell_command_with_a_secret_still_runs_locally(session, apps):
    client = FakeClassifier(decision("shell_request", 0.97))
    out = run(f"curl -X POST {HOOK}", session, apps, client)
    assert out.kind is OutcomeKind.DECISION and out.decision.intent is Intent.SHELL
    assert client.states == []
