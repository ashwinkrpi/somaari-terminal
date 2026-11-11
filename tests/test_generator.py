"""The generator chain: fallback rules, strict parsing, privacy, answers (fake providers)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from generator_fakes import FakeProvider, err, fake_generator, never_called, proposal_json

from somaari_terminal.ai import generator as gen
from somaari_terminal.ai.generator import (
    BAD_PROPOSAL_MESSAGE,
    NO_GENERATOR_MESSAGE,
    GenContext,
    Generator,
    GeneratorError,
    OutputTail,
    ProviderError,
    answer_input,
    parse_proposal,
    provider_chain,
    refers_to_last_output,
)
from somaari_terminal.ai.ollama_client import OllamaClient
from somaari_terminal.config import AppConfig
from somaari_terminal.context import build_generator_context

CTX = GenContext(request="what is using my RAM?", os="Debian GNU/Linux 12", current_folder="x")


def chain(**providers):
    openrouter = providers.get("openrouter") or FakeProvider("openrouter")
    anthropic = providers.get("anthropic") or FakeProvider("anthropic")
    return fake_generator(openrouter=openrouter, anthropic=anthropic), openrouter, anthropic


# --- parsing -----------------------------------------------------------------------------------


def test_parse_valid_proposal():
    p = parse_proposal(proposal_json("ps aux --sort=-%mem | head", "Top memory users."))
    assert p.command == "ps aux --sort=-%mem | head" and not p.cannot


def test_parse_tolerates_one_json_fence_only():
    assert parse_proposal("```json\n" + proposal_json() + "\n```").command == "ls -la"
    with pytest.raises(ProviderError) as e:
        parse_proposal("Sure! Here you go: " + proposal_json())
    assert e.value.kind == "invalid"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        json.dumps({"command": "ls"}),  # missing explanation
        json.dumps({"command": "ls", "explanation": "x", "requires_confirmation": False}),
        json.dumps({"command": ["ls"], "explanation": "x"}),
        json.dumps({"command": "ls", "explanation": "x"}) + json.dumps({"command": "rm"}),
        json.dumps({"command": "x" * 1001, "explanation": "x"}),
    ],
)
def test_parse_rejects_anything_else(text):
    with pytest.raises(ProviderError) as e:
        parse_proposal(text)
    assert e.value.kind == "invalid"


@pytest.mark.parametrize(
    "command, explanation, cannot",
    [
        ("", "cannot: needs a file name", True),
        ("", "", True),
        ("ls", "Cannot be sure, but this lists files", True),
        ("ls", "Lists files.", False),
    ],
)
def test_cannot(command, explanation, cannot):
    assert parse_proposal(proposal_json(command, explanation)).cannot is cannot


# --- fallback ----------------------------------------------------------------------------------


def test_first_provider_answers_and_names_its_model():
    g, openrouter, anthropic = chain()
    p = g.generate_command(CTX)
    assert (p.command, p.provider, p.model) == ("ls -la", "openrouter", "openrouter/test-model")
    assert anthropic.calls == []


@pytest.mark.parametrize("kind", ["timeout", "rate_limit", "server", "offline", "auth"])
def test_falls_back_on_provider_errors(kind):
    g, openrouter, anthropic = chain(openrouter=FakeProvider("openrouter", [err(kind)]))
    p = g.generate_command(CTX)
    assert p.provider == "anthropic"
    assert len(openrouter.calls) == 1  # no same-provider retry for these
    assert [a.kind for a in p.attempts] == [kind, "ok"]


def test_invalid_json_is_retried_once_then_falls_back():
    g, openrouter, anthropic = chain(openrouter=FakeProvider("openrouter", ["nope", "{bad"]))
    p = g.generate_command(CTX)
    assert len(openrouter.calls) == 2 and len(anthropic.calls) == 1
    assert p.provider == "anthropic"


def test_invalid_then_valid_on_same_provider():
    g, openrouter, anthropic = chain(
        openrouter=FakeProvider("openrouter", ["junk", proposal_json()])
    )
    assert g.generate_command(CTX).provider == "openrouter"
    assert len(openrouter.calls) == 2 and anthropic.calls == []


def test_valid_cannot_is_final():
    cannot = proposal_json("", "cannot: I don't know which file you mean")
    g, openrouter, anthropic = chain(openrouter=FakeProvider("openrouter", [cannot]))
    p = g.generate_command(CTX)
    assert p.cannot and p.provider == "openrouter" and p.command == ""
    assert len(openrouter.calls) == 1 and anthropic.calls == []


def test_malformed_json_from_every_provider():
    g, openrouter, anthropic = chain(
        openrouter=FakeProvider("openrouter", ["```\nnope\n```"]),
        anthropic=FakeProvider("anthropic", ['{"command": 1}']),
    )
    with pytest.raises(GeneratorError) as e:
        g.generate_command(CTX)
    assert e.value.message == BAD_PROPOSAL_MESSAGE == "Router error: invalid proposal received."
    assert len(openrouter.calls) == 2 and len(anthropic.calls) == 2


def test_every_provider_down_says_why():
    g, _, _ = chain(
        openrouter=FakeProvider("openrouter", [err("rate_limit")]),
        anthropic=FakeProvider("anthropic", ok=False, reason="no key"),
    )
    with pytest.raises(GeneratorError) as e:
        g.generate_command(CTX)
    assert e.value.message == (
        "AI generator unavailable — openrouter: rate limited · anthropic: no key"
    )


def test_unavailable_provider_is_skipped_without_a_call():
    g, openrouter, anthropic = chain(openrouter=FakeProvider("openrouter", ok=False))
    assert g.generate_command(CTX).provider == "anthropic"
    assert openrouter.calls == []


def test_request_content_is_the_context_only():
    g, openrouter, _ = chain()
    g.generate_command(CTX)
    call = openrouter.calls[0]
    assert json.loads(call["user"]) == CTX.payload()
    assert "exactly one JSON object" in call["system"]
    assert call["max_tokens"] == AppConfig().generator.max_tokens


def test_cancel_stops_before_the_next_provider():
    cancel = threading.Event()

    class StoppedWhileWaiting(FakeProvider):
        def complete_json(self, system, user, max_tokens):
            cancel.set()  # the user pressed Stop while this request was in flight
            raise err("timeout")

    g, _, anthropic = chain(openrouter=StoppedWhileWaiting("openrouter"))
    with pytest.raises(GeneratorError):
        g.generate_command(CTX, cancel)
    assert anthropic.calls == []


# --- availability and privacy ------------------------------------------------------------------


def test_available_reports_reasons():
    g, _, _ = chain(
        openrouter=FakeProvider("openrouter", ok=False, reason="no key"),
        anthropic=FakeProvider("anthropic", ok=False, reason="cloud off"),
    )
    assert g.available() == (False, "openrouter: no key; anthropic: cloud off")
    with pytest.raises(GeneratorError) as e:
        g.generate_command(CTX)
    assert e.value.message == NO_GENERATOR_MESSAGE


def test_allow_cloud_false_sends_nothing(monkeypatch):
    """Real providers, keys present, cloud off: nothing is built, nothing is sent."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-" + "k" * 32)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-" + "k" * 32)
    cfg = AppConfig.model_validate({"privacy": {"allow_cloud": False}})
    g = Generator(cfg)
    assert g.available() == (False, "openrouter: cloud off; anthropic: cloud off")
    with pytest.raises(GeneratorError) as e:
        g.generate_command(CTX)
    assert e.value.message == NO_GENERATOR_MESSAGE
    with pytest.raises(GeneratorError):
        list(g.answer("hi"))
    # The providers were created but never built an HTTP client (conftest would raise).
    for provider in g._providers.values():
        assert getattr(provider, "_client", None) is None


def test_cloud_providers_refuse_to_send_when_cloud_off(monkeypatch):
    from somaari_terminal.ai.anthropic_client import AnthropicClient
    from somaari_terminal.ai.openrouter_client import OpenRouterClient

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-" + "k" * 32)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-" + "k" * 32)
    cfg = AppConfig.model_validate({"privacy": {"allow_cloud": False}})
    import httpx2

    for cls in (OpenRouterClient, AnthropicClient):
        client = cls(cfg, transport=httpx2.MockTransport(never_called))
        with pytest.raises(ProviderError) as e:
            client.complete_json("s", "u", 16)
        assert e.value.kind == "unavailable"
        with pytest.raises(ProviderError):
            list(client.stream_text("s", "u", 16))


def test_real_providers_without_keys_are_unavailable():
    g = Generator(AppConfig())
    ok, reason = g.available()
    assert not ok and reason == "openrouter: no key; anthropic: no key"


def test_ollama_only_in_chain_when_enabled():
    assert provider_chain(AppConfig()) == ["openrouter", "anthropic"]
    listed = AppConfig.model_validate({"generator": {"providers": ["ollama", "anthropic"]}})
    assert provider_chain(listed) == ["anthropic"]  # listed but disabled → skipped
    enabled = AppConfig.model_validate({"ollama": {"enabled": True}})
    assert provider_chain(enabled) == ["openrouter", "anthropic", "ollama"]


def test_ollama_never_contacted_when_disabled():
    import httpx2

    g = Generator(
        AppConfig(),
        providers={
            "openrouter": FakeProvider("openrouter", ok=False),
            "anthropic": FakeProvider("anthropic", ok=False),
        },
    )
    ollama = OllamaClient(AppConfig(), transport=httpx2.MockTransport(never_called))
    g._providers["ollama"] = ollama
    assert g.available()[0] is False
    assert ollama.available() == (False, "off")
    assert ollama._client is None


def test_ollama_not_running_message():
    import httpx2

    def refuse(request):
        raise httpx2.ConnectError("refused", request=request)

    cfg = AppConfig.model_validate({"ollama": {"enabled": True}, "privacy": {"allow_cloud": False}})
    g = Generator(
        cfg,
        providers={
            "openrouter": FakeProvider("openrouter", ok=False, reason="cloud off"),
            "anthropic": FakeProvider("anthropic", ok=False, reason="cloud off"),
            "ollama": OllamaClient(cfg, transport=httpx2.MockTransport(refuse)),
        },
    )
    with pytest.raises(GeneratorError) as e:
        g.generate_command(CTX)
    assert e.value.message == "Ollama not running (http://localhost:11434)."


# --- context -----------------------------------------------------------------------------------


def test_generator_context_is_minimal(isolated_home, monkeypatch):
    monkeypatch.setenv("SECRET_THING", "hunter2")
    cwd = isolated_home / "code" / "proj"
    ctx = build_generator_context("  list files  ", cwd, AppConfig())
    assert ctx.payload() == {  # what is sent; no history yet
        "request": "list files",
        "os": ctx.os,
        "shell": "bash",
        "current_folder": "proj",  # folder name only by default
    }
    shared = AppConfig.model_validate({"privacy": {"share_paths": True}})
    assert build_generator_context("x", cwd, shared).current_folder == str(cwd)


def test_generator_context_caps_and_redacts_the_request():
    cfg = AppConfig.model_validate({"generator": {"max_request_chars": 100}})
    ctx = build_generator_context("use key sk-or-v1-" + "a" * 40 + " " + "b" * 200, Path("/"), cfg)
    assert "sk-or" not in ctx.request and "[REDACTED]" in ctx.request
    assert len(ctx.request) <= 102


# --- answers -----------------------------------------------------------------------------------


def test_answer_streams_header_then_text():
    g, openrouter, _ = chain()
    events = list(g.answer("explain symlinks"))
    assert [(e.kind, e.text) for e in events] == [
        ("header", ""),
        ("text", "Hello "),
        ("text", "there."),
    ]
    assert events[0].provider == "openrouter" and events[0].model == "openrouter/test-model"
    assert openrouter.stream_calls[0]["user"] == "explain symlinks"
    assert "never claim you ran" in openrouter.stream_calls[0]["system"].lower()


def test_answer_leading_blank_lines_are_dropped():
    g, _, anthropic = chain(
        openrouter=FakeProvider("openrouter", chunks=["\n\n", "  Hi\n", "there"])
    )
    assert [e.text for e in g.answer("hi")] == ["", "Hi\n", "there"]
    assert anthropic.stream_calls == []  # whitespace first is not an empty answer


def test_answer_falls_back_before_first_chunk():
    g, _, anthropic = chain(openrouter=FakeProvider("openrouter", chunks=err("rate_limit")))
    events = list(g.answer("hi"))
    assert events[0].provider == "anthropic"
    assert len(anthropic.stream_calls) == 1


def test_answer_does_not_fall_back_mid_stream():
    g, _, anthropic = chain(
        openrouter=FakeProvider("openrouter", chunks=["partial ", err("server")])
    )
    events = list(g.answer("hi"))
    assert [e.kind for e in events] == ["header", "text", "error"]
    assert anthropic.stream_calls == []


def test_empty_answer_falls_back():
    g, _, anthropic = chain(openrouter=FakeProvider("openrouter", chunks=[]))
    assert list(g.answer("hi"))[0].provider == "anthropic"


TOOL_CALL = (
    "<|tool_call_start|>[web_search(query='capital of Bosnia and Herzegovina'), "
    "web_search(query='Bosnia capital city')]<|tool_call_end|>"
)


def test_answer_that_is_only_a_tool_call_falls_back():
    """A free model "answered" with a raw tool call: nothing of it is shown, the next
    provider answers instead."""
    g, _, anthropic = chain(openrouter=FakeProvider("openrouter", chunks=[TOOL_CALL]))
    events = list(g.answer("what is the capital of bosnia"))
    assert [(e.kind, e.provider) for e in events][0] == ("header", "anthropic")
    assert "tool_call" not in "".join(e.text for e in events)
    assert len(anthropic.stream_calls) == 1


def test_answer_tool_call_split_across_chunks_is_removed():
    pieces = [
        "<|tool_",
        "call_start|>[web_search(query='x')",
        "]<|tool_call_",
        "end|>",
        "Sara",
        "jevo.",
    ]
    g, _, anthropic = chain(openrouter=FakeProvider("openrouter", chunks=pieces))
    events = list(g.answer("capital of bosnia"))
    assert events[0].kind == "header" and events[0].provider == "openrouter"
    assert "".join(e.text for e in events) == "Sarajevo."
    assert anthropic.stream_calls == []


def test_answer_text_around_a_tool_call_is_kept():
    chunks = ["Sarajevo.\n", TOOL_CALL, "<|im_end|>"]
    g, _, _ = chain(openrouter=FakeProvider("openrouter", chunks=chunks))
    assert "".join(e.text for e in g.answer("capital of bosnia")) == "Sarajevo.\n"


def test_answer_filter_leaves_ordinary_text_alone():
    from somaari_terminal.ai.generator import AnswerFilter

    def run(*chunks):
        f = AnswerFilter()
        return "".join(f.feed(c) for c in chunks) + f.flush()

    assert run("if a <", " b and x <| y |> z") == "if a < b and x <| y |> z"
    assert run("pipe: a <|", " not a token") == "pipe: a <| not a token"
    assert run("ends with <") == "ends with <"
    assert run("a<|eot_id|>b") == "ab"
    assert run("kept <|tool_call_start|>never closed") == "kept "
    assert run("<|" + "x" * 80 + " no close") == "<|" + "x" * 80 + " no close"


def test_answer_only_tool_calls_everywhere_is_an_error():
    g, _, _ = chain(
        openrouter=FakeProvider("openrouter", chunks=[TOOL_CALL]),
        anthropic=FakeProvider("anthropic", chunks=[TOOL_CALL]),
    )
    with pytest.raises(GeneratorError) as e:
        list(g.answer("capital of bosnia"))
    assert [a.detail for a in e.value.attempts] == ["empty answer", "empty answer"]


def test_answer_all_fail():
    g, _, _ = chain(
        openrouter=FakeProvider("openrouter", chunks=err("timeout")),
        anthropic=FakeProvider("anthropic", chunks=err("offline")),
    )
    with pytest.raises(GeneratorError) as e:
        list(g.answer("hi"))
    assert (
        e.value.message == "AI generator unavailable — openrouter: timed out · anthropic: offline"
    )


def test_answer_cancel_stops_stream():
    cancel = threading.Event()
    g, _, anthropic = chain(openrouter=FakeProvider("openrouter", chunks=["a", "b", "c"]))
    out = []
    for event in g.answer("hi", cancel):
        out.append(event)
        if event.kind == "text":
            cancel.set()
    assert [e.text for e in out if e.kind == "text"] == ["a"]
    assert anthropic.stream_calls == []


@pytest.mark.parametrize(
    "text, expected",
    [
        ("summarise that", True),
        ("summarize the output", True),
        ("explain this", True),
        ("what does that mean?", True),
        ("summarize this text: the meeting moved to Friday", False),
        ("explain what a symlink is", False),
        ("write a poem about the sea", False),
    ],
)
def test_refers_to_last_output(text, expected):
    assert refers_to_last_output(text) is expected


def test_answer_input_adds_capped_redacted_output_tail_only_when_referred_to():
    cfg = AppConfig.model_validate({"privacy": {"output_chars": 50}})
    output = "x" * 200 + "\nTOKEN=abcdef123456 done"
    message = answer_input("summarise that", output, cfg)
    assert message.startswith("summarise that\n\nOutput of my last command")
    tail = message.split("<output>\n")[1].split("\n</output>")[0]
    assert "abcdef123456" not in tail and "[REDACTED]" in tail
    assert len(tail) <= 50
    assert answer_input("explain symlinks", output, cfg) == "explain symlinks"
    off = AppConfig.model_validate({"privacy": {"output_chars": 0}})
    assert answer_input("summarise that", output, off) == "summarise that"


def test_output_tail_strips_ansi_and_keeps_the_end():
    tail = OutputTail(10)
    tail.feed("\x1b[31mred\x1b[0m text that is long\r\n")
    assert tail.text == "t is long\n" and "\x1b" not in tail.text
    tail.reset()
    assert tail.text == ""
    OutputTail(0).feed("ignored")


def test_generator_module_imports_no_provider_sdk():
    import subprocess
    import sys

    code = (
        "import sys, somaari_terminal.ai.generator, somaari_terminal.router, "
        "somaari_terminal.context;"
        "print('anthropic' in sys.modules, 'httpx2' in sys.modules, "
        "'somaari_terminal.ai.anthropic_client' in sys.modules)"
    )
    run = [sys.executable, "-c", code]
    out = subprocess.run(run, capture_output=True, text=True, check=True)  # noqa: S603 (fixed code)
    assert out.stdout.split() == ["False", "False", "False"]


def test_close_closes_providers():
    g, openrouter, anthropic = chain()
    g.close()
    assert openrouter.closed and anthropic.closed


def test_prompts_exist():
    assert (gen.PROMPTS_DIR / gen.COMMAND_PROMPT).is_file()
    assert (gen.PROMPTS_DIR / gen.ANSWER_PROMPT).is_file()


# --- status (Stage 10) -------------------------------------------------------------------------


def test_cloud_keys_match_the_clients():
    from somaari_terminal.ai import anthropic_client, openrouter_client

    assert gen.CLOUD_KEYS == {
        "openrouter": openrouter_client.API_KEY_ENV,
        "anthropic": anthropic_client.API_KEY_ENV,
    }


def test_cloud_ready_needs_a_key_and_cloud(monkeypatch):
    g = fake_generator()
    assert not g.cloud_ready()  # no keys in tests
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-" + "k" * 32)
    assert g.cloud_ready()
    off = fake_generator(AppConfig.model_validate({"privacy": {"allow_cloud": False}}))
    assert not off.cloud_ready()
    only_ollama = fake_generator(AppConfig.model_validate({"generator": {"providers": []}}))
    assert not only_ollama.cloud_ready()


def test_ollama_status_off_never_touches_the_provider():
    probe = FakeProvider("ollama")
    probe.available = lambda: (_ for _ in ()).throw(AssertionError("probed"))
    g = fake_generator(AppConfig(), ollama=probe)
    assert g.ollama_status() is None


def test_ollama_status_when_enabled():
    cfg = AppConfig.model_validate({"ollama": {"enabled": True}})
    down = FakeProvider("ollama", ok=False, reason="Ollama not running (http://localhost:11434).")
    assert fake_generator(cfg, ollama=down).ollama_status() == (
        False,
        "Ollama not running (http://localhost:11434).",
    )
    assert fake_generator(cfg, ollama=FakeProvider("ollama")).ollama_status() == (True, "ok")
