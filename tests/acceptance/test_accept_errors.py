"""Part E "Error handling messages": the exact message, and what may still execute."""

from __future__ import annotations

import httpx2
import pytest
from accept_helpers import chooser_lines
from generator_fakes import FakeProvider, err, proposal_json
from jev_fakes import decision

from somaari_terminal.ai.generator import Generator
from somaari_terminal.ai.jev_client import JevBadResponse, JevOffline, JevRateLimited
from somaari_terminal.ai.ollama_client import OllamaClient
from somaari_terminal.config import AppConfig
from somaari_terminal.security import Verdict

UNAVAILABLE = "AI routing unavailable — type a command, path or URL."
BAD_DECISION = "Router error: invalid decision received."
BAD_PROPOSAL = "Router error: invalid proposal received."
UNSURE = "I couldn't confidently work out what you want."
NO_GENERATOR = "No AI generator available."


def nothing_ai_ran(term):
    return all(p.calls == [] and p.stream_calls == [] for p in term.gen.values())


def assert_deterministic_paths_work(term):
    out = term.submit("echo still-works")
    assert out.started == ["echo still-works"]
    out = term.submit("github.com")
    assert out.launches == [["/usr/bin/xdg-open", "https://github.com"]]


# --- Jev unavailable / broken ------------------------------------------------------------------


def test_no_key(term, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY")
    out = term.submit("show me the files here")
    assert out.text.rstrip().endswith(UNAVAILABLE)
    assert term.jev.states == [] and not out.executed and out.launches == []
    assert out.route == "unavailable"
    assert_deterministic_paths_work(term)


@pytest.mark.parametrize("error", [JevOffline("cannot reach TypeSafe"), JevRateLimited("429")])
def test_network_down_or_rate_limited(term, error):
    term.jev.result = error
    out = term.submit("show me the files here")
    assert out.text.rstrip().endswith(UNAVAILABLE)
    assert not out.executed and out.launches == [] and nothing_ai_ran(term)
    assert_deterministic_paths_work(term)


def test_jev_bad_response(term):
    term.jev.result = JevBadResponse("junk")
    out = term.submit("show me the files here")
    assert out.text.rstrip().endswith(BAD_DECISION)
    assert not out.executed and out.launches == [] and out.checks == []
    assert nothing_ai_ran(term)


# --- generator ---------------------------------------------------------------------------------


def test_bad_json_twice_on_every_provider(term):
    term.jev.result = decision("shell_request", 0.95)
    term.gen["openrouter"].replies = ["not json"]
    term.gen["anthropic"].replies = ['{"command": "ls"}']  # missing explanation
    out = term.submit("show me the files here")
    assert out.text.rstrip().endswith(BAD_PROPOSAL)
    assert len(term.gen["openrouter"].calls) == 2  # one retry on the same provider
    assert len(term.gen["anthropic"].calls) == 2
    assert out.checks == [] and not out.executed


@pytest.mark.parametrize(
    "failure",
    [
        [err("timeout", "timed out")],
        [err("rate_limit", "rate limited (429)")],
        [err("server", "service error (503)")],
        ["not json", "still not json"],  # invalid twice
    ],
    ids=["timeout", "429", "5xx", "invalid-twice"],
)
def test_openrouter_fails_falls_back_to_claude(term, failure):
    term.jev.result = decision("shell_request", 0.95, risk=0.02)
    term.gen["openrouter"].replies = failure
    term.gen["anthropic"].replies = [proposal_json("ls -la", "Lists files.")]
    out = term.submit("show me the files here")
    assert "[AI via anthropic · anthropic/test-model] proposed: ls -la — Lists files." in out.text
    assert out.origin == "ai" and out.verdict is Verdict.ALLOW  # only after the policy check
    assert out.started == ["ls -la"]


def test_claude_fallback_proposal_still_policy_checked(term):
    term.jev.result = decision("shell_request", 0.95, risk=0.02)
    term.gen["openrouter"].replies = [err("server", "service error (502)")]
    term.gen["anthropic"].replies = [proposal_json("rm -rf build", "Deletes build.")]
    out = term.submit("clean the build")
    assert "[AI via anthropic" in out.text
    assert out.origin == "ai" and out.verdict is Verdict.CONFIRM and not out.executed


# --- low confidence ----------------------------------------------------------------------------


def test_low_confidence_runs_only_after_a_pick(term):
    term.jev.result = decision("shell_request", 0.3, p=0.45)
    term.gen["openrouter"].replies = [proposal_json("ls -la", "Lists files.")]
    out = term.submit("files stuff")
    assert UNSURE in out.text
    options = chooser_lines(out.text)
    assert options[0] == "1) Have AI write the command (45%)" and options[-1].endswith("Cancel")
    assert not out.executed and out.launches == [] and nothing_ai_ran(term)

    picked = term.choose(1)
    assert picked.origin == "ai" and picked.verdict is Verdict.ALLOW
    assert picked.started == ["ls -la"]


def test_low_confidence_cancel(term):
    term.jev.result = decision("web_search", 0.3, p=0.4)
    out = term.submit("pi thing")
    options = chooser_lines(out.text)
    picked = term.choose(len(options))  # Cancel is last
    assert "cancelled — nothing was run" in picked.text
    assert not picked.executed and picked.launches == [] and nothing_ai_ran(term)


# --- no generator ------------------------------------------------------------------------------


def test_no_generator_keys(term):
    # A real Generator: no OpenRouter/Anthropic key and Ollama off → nothing to call.
    term.win.generator = Generator(term.win._config)
    term.jev.result = decision("shell_request", 0.95)
    out = term.submit("show me the files here")
    assert NO_GENERATOR in out.text
    assert chooser_lines(out.text) == [
        "1) search the web for it",
        "2) type the command myself",
        "3) cancel",
    ]
    assert not out.executed and out.checks == []
    picked = term.choose(1)  # only after the user picks
    assert picked.launches and picked.launches[0][-1].startswith("https://duckduckgo.com/?q=")
    assert not picked.executed


def test_allow_cloud_off_turns_off_ai_routing(term_for):
    # Jev is a cloud service too: with privacy.allow_cloud off there is no AI routing at all,
    # so Part E's "allow_cloud off" row ends at the routing-unavailable message.
    term = term_for(AppConfig.model_validate({"privacy": {"allow_cloud": False}}))
    out = term.submit("show me the files here")
    assert out.text.rstrip().endswith(UNAVAILABLE)
    assert term.jev.states == [] and not out.executed and nothing_ai_ran(term)
    assert_deterministic_paths_work(term)


def test_ollama_enabled_but_unreachable(term_for):
    def refused(request):
        raise httpx2.ConnectError("connection refused", request=request)

    cfg = AppConfig.model_validate({"ollama": {"enabled": True}})
    term = term_for(cfg)
    term.win.generator = Generator(
        cfg,
        providers={
            "openrouter": FakeProvider("openrouter", ok=False, reason="no key"),
            "anthropic": FakeProvider("anthropic", ok=False, reason="no key"),
            "ollama": OllamaClient(cfg, transport=httpx2.MockTransport(refused)),
        },
    )
    term.jev.result = decision("shell_request", 0.95)
    out = term.submit("show me the files here")
    assert "Ollama not running (http://localhost:11434)." in out.text
    assert NO_GENERATOR in out.text  # + the chooser: search / type it / cancel
    assert term.win.ollama_label.text() == "Ollama not running"
    assert not out.executed and out.checks == []
