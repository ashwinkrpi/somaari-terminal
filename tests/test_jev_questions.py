import pytest

from somaari_terminal.ai import jev_questions as q
from somaari_terminal.config import AppConfig, ConfigError, load_config
from somaari_terminal.router import CHOICE_LABELS, JEV_TO_INTENT


def test_intent_options_are_the_required_set():
    assert set(q.JEV_INTENTS) == {
        "shell_request",
        "open_file",
        "open_directory",
        "open_application",
        "web_search",
        "ask_ai",
        "help",
        "unknown",
    }


def test_router_maps_every_option():
    assert set(JEV_TO_INTENT) == set(q.JEV_INTENTS)
    assert set(CHOICE_LABELS) == set(q.JEV_INTENTS)


@pytest.mark.parametrize("name", q.JEV_INTENTS)
def test_every_option_has_description_and_examples(name):
    option = q.INTENT_OPTIONS[name]
    assert option["what"].strip()
    assert 1 <= len(option["examples"]) <= 4
    assert all(e.strip() for e in option["examples"])


def test_instructions_point_at_the_request_field():
    assert "`request`" in q.INTENT_INSTRUCTIONS["question"]
    assert "`request`" in q.DESTRUCTIVE_INSTRUCTIONS


def test_build_questions_fan_out():
    questions = q.build_questions()
    assert set(questions) == {q.INTENT_QUESTION_ID, q.DESTRUCTIVE_QUESTION_ID}
    intent = questions[q.INTENT_QUESTION_ID]
    assert intent.type == "choice"
    assert list(intent.criteria) == list(q.JEV_INTENTS)
    risk = questions[q.DESTRUCTIVE_QUESTION_ID]
    assert risk.type == "noul"
    assert set(risk.criteria) == {"true", "false"}


def test_questions_version_is_stable_hash():
    assert len(q.QUESTIONS_VERSION) == 12
    assert q._version() == q.QUESTIONS_VERSION


def test_default_thresholds_ordered():
    assert 0 < q.ASK_THRESHOLD <= q.ACT_THRESHOLD <= 1
    assert 0 < q.DESTRUCTIVE_RISK_THRESHOLD < 1
    assert q.thresholds(AppConfig()) == (q.ACT_THRESHOLD, q.ASK_THRESHOLD)


def test_config_overrides_thresholds():
    cfg = AppConfig.model_validate({"router": {"act_threshold": 0.9, "ask_threshold": 0.3}})
    assert q.thresholds(cfg) == (0.9, 0.3)


def test_ask_never_above_act_when_only_act_is_lowered():
    cfg = AppConfig.model_validate({"router": {"act_threshold": 0.4}})
    assert q.thresholds(cfg) == (0.4, 0.4)


def test_config_rejects_ask_above_act(user_config_file):
    user_config_file.write_text("router:\n  act_threshold: 0.5\n  ask_threshold: 0.8\n")
    with pytest.raises(ConfigError, match="ask_threshold"):
        load_config()


def test_config_rejects_threshold_out_of_range(user_config_file):
    user_config_file.write_text("router:\n  act_threshold: 1.5\n")
    with pytest.raises(ConfigError, match="router.act_threshold"):
        load_config()
