"""--profile timings (profiling.py), the flag, and lazy loading of the AI SDKs."""

from __future__ import annotations

import io
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from somaari_terminal import profiling
from somaari_terminal.__main__ import main

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def profile_out():
    buf = io.StringIO()
    profiling.enable(buf)
    yield buf
    profiling.disable()


def test_off_by_default_and_free():
    assert not profiling.enabled()
    assert profiling.start_input() is None
    profiling.phase("anything")  # no handler, no error


def test_phase_lines(profile_out):
    profiling.phase("config loaded")
    profiling.phase("first frame", rss=True)
    lines = profile_out.getvalue().splitlines()
    assert lines[0].startswith("profile: startup config loaded ")
    assert " ms (cpu " in lines[0] and "rss" not in lines[0]
    assert lines[1].startswith("profile: startup first frame ") and lines[1].endswith(" MB")


def test_input_timer_steps_once_and_finishes_once(profile_out):
    timer = profiling.start_input()
    assert timer is not None and timer.serial == 1
    timer.step("route")
    timer.step("first output")
    timer.step("first output")  # only the first time counts
    line = timer.finish("shell/detector")
    assert line.startswith("input #1 shell/detector: · route ")
    assert line.count("first output") == 1 and " · done " in line
    assert timer.finish("again") == ""
    timer.step("late")  # ignored after finish
    assert profile_out.getvalue().count("input #1") == 1
    assert profiling.start_input().serial == 2


def test_output_is_redacted(profile_out):
    profiling.phase("token=sk-ant-api03-" + "x" * 40)
    assert "xxxxxxxx" not in profile_out.getvalue()


def test_process_age_and_rss_on_linux():
    age, rss = profiling.process_age_s(), profiling.rss_mb()
    assert age is not None and 0 < age < 24 * 3600
    assert rss is not None and rss > 10


def test_profile_flag_enables_profiling(monkeypatch):
    seen = []
    monkeypatch.setattr("somaari_terminal.app.run", lambda: seen.append(profiling.enabled()) or 0)
    try:
        assert main(["--profile"]) == 0
    finally:
        profiling.disable()
    assert seen == [True]


def test_without_profile_flag_stays_off(monkeypatch):
    seen = []
    monkeypatch.setattr("somaari_terminal.app.run", lambda: seen.append(profiling.enabled()) or 0)
    assert main([]) == 0
    assert seen == [False]


def run_isolated(code: str) -> str:
    """Run code in a fresh interpreter, so sys.modules shows what it really imported."""
    result = subprocess.run(  # noqa: S603 — our own interpreter and test code
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=REPO,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_window_starts_without_ai_sdks(isolated_home):
    out = run_isolated(
        """
        import os, sys
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from somaari_terminal.gui.main_window import MainWindow
        app = QApplication([])
        w = MainWindow()
        w.show()
        app.processEvents()
        print(sorted(m for m in ("typesafe_sdk", "anthropic", "httpx2") if m in sys.modules))
        w.pool.shutdown(5000)
        """
    )
    assert out == "[]"


def test_claude_fallback_needs_no_anthropic_sdk(isolated_home):
    """OpenRouter down → Claude answers over plain httpx2; the ~26 MB SDK is never imported."""
    out = run_isolated(
        """
        import json, os, sys
        sys.path.insert(0, "tests")
        import httpx2
        from generator_fakes import OPENROUTER_KEY, proposal_json
        from somaari_terminal.ai.generator import Generator
        from somaari_terminal.ai import anthropic_client, openrouter_client
        from somaari_terminal.config import AppConfig
        from somaari_terminal.context import build_generator_context
        from pathlib import Path

        os.environ["OPENROUTER_API_KEY"] = OPENROUTER_KEY
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-api03-" + "t" * 32
        cfg = AppConfig()
        claude = {
            "type": "message", "role": "assistant", "model": "claude-haiku-4-5-20251001",
            "content": [{"type": "text", "text": proposal_json("ls")}],
            "stop_reason": "end_turn",
        }

        def mocked(cls, response):
            class Mocked(cls):
                def __init__(self, cfg):
                    super().__init__(cfg, transport=httpx2.MockTransport(lambda r: response))
            return Mocked

        # The real provider chain (build_provider), with only the HTTP mocked.
        openrouter_client.OpenRouterClient = mocked(
            openrouter_client.OpenRouterClient, httpx2.Response(503, json={})
        )
        anthropic_client.AnthropicClient = mocked(
            anthropic_client.AnthropicClient, httpx2.Response(200, json=claude)
        )
        gen = Generator(cfg)
        proposal = gen.generate_command(build_generator_context("list", Path.cwd(), cfg, []))
        print(proposal.provider, proposal.command, "anthropic" in sys.modules)
        """
    )
    assert out == "anthropic ls False"


def test_perf_bench_parses_profile_lines(profile_out):
    """scripts/perf_bench.py reads these lines back; keep the formats in step."""
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        import perf_bench
    finally:
        sys.path.remove(str(REPO / "scripts"))
    timer = profiling.start_input()
    timer.step("route")
    timer.finish("shell/user")
    (match,) = perf_bench.timing_lines(profile_out)
    assert match["route"] == "shell/user" and " · route " in match["steps"]
    profiling.phase("first frame (idle)", rss=True)
    assert perf_bench.STARTUP_LINE.match(profile_out.getvalue().splitlines()[-1])
