"""The input flow (controller.py) through a fake front end: no Qt, jobs run inline."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from generator_fakes import FakeProvider, err, fake_generator, proposal_json
from jev_fakes import TEST_KEY, FakeClassifier, decision

from somaari_terminal import controller as controller_mod
from somaari_terminal import openers, security
from somaari_terminal.ai.jev_client import JevOffline
from somaari_terminal.config import AppConfig
from somaari_terminal.controller import AiStatus, Controller, GenStatus, Job, Opened, RunState
from somaari_terminal.output import OutputKind

REPO = Path(__file__).resolve().parents[1]


class InlineContext:
    def __init__(self, job: Job):
        self._job = job

    @property
    def cancelled(self) -> bool:
        return self._job.is_cancelled

    def emit(self, text, kind=OutputKind.STDOUT):
        if self._job.on_output is not None:
            self._job.on_output(text, OutputKind(kind).value)

    def set_secret(self, reading):
        if self._job.on_secret is not None:
            self._job.on_secret(reading)


class FakeFrontEnd:
    """Records what the controller asks for; jobs and background work run inline."""

    def __init__(self):
        self.ctl: Controller | None = None
        self.lines: list[tuple[str, str]] = []  # (text, kind)
        self.links: list[tuple[str, str]] = []
        self.stream = ""
        self.input = ""
        self.recall: list[str] = []
        self.history: list[str] = []
        self.states: list[RunState] = []
        self.confirms: list[security.ValidationResult] = []
        self.approve = False  # the scripted answer to confirm()
        self.started: list[str] | None = None  # set to a list to record instead of running
        self.handoffs: list[tuple[str, str]] = []
        self.opened: list = []
        self.copied: list[str] = []
        self.closed = False
        self.cleared = 0
        self.cwd: Path | None = None
        self.file_to_pick = ""

    # output
    def show_line(self, text, kind=OutputKind.STDOUT):
        self.lines.append((text, str(kind)))

    def show_link(self, text, href):
        self.links.append((text, href))

    def feed(self, text, kind):
        self.stream += text

    def end_stream(self):
        pass

    def fresh_line(self):
        pass

    def clear_output(self):
        self.cleared += 1

    def columns_rows(self):
        return 80, 24

    # input
    def set_input(self, text):
        self.input = text

    def recall_history(self):
        return self.recall

    def set_history(self, entries, recall):
        self.history = list(entries)
        if recall is not None:
            self.recall = list(recall)

    def set_choice_count(self, count):
        pass

    def set_secret(self, reading):
        pass

    # state
    def set_run_state(self, state):
        self.states.append(state)

    def status_changed(self):
        pass

    def cwd_changed(self, cwd):
        self.cwd = cwd

    # work
    def start_job(self, job):
        try:
            result = job.fn(InlineContext(job))
        except Exception as e:  # noqa: BLE001 (like the GUI worker: report, don't raise)
            if job.on_failed is not None:
                job.on_failed(str(e))
        else:
            if not job.is_cancelled and job.on_finished is not None:
                job.on_finished(result)
        finally:
            if job.on_done is not None:
                job.on_done()

    def run_background(self, fn, name, on_result=None, on_done=None):
        result = fn()
        if on_result is not None:
            on_result(result)
        if on_done is not None:
            on_done()

    def start_command(self, command):
        if self.started is not None:
            self.started.append(command)
        else:
            self.ctl.run_in_pty(command)

    def hand_off(self, command, reason):
        self.handoffs.append((command, reason))
        return "handed off"

    def confirm(self, result):
        self.confirms.append(result)
        self.ctl.confirm_done(result, self.approve)

    def open_target(self, decision):
        self.opened.append(decision)
        return Opened(f"opening {decision.target or decision.search_query}", opened="x")

    def pick_file(self):
        self.ctl.open_file(self.file_to_pick)

    def copy_text(self, text):
        self.copied.append(text)

    def close(self):
        self.closed = True

    # helpers
    @property
    def text(self) -> str:
        return "\n".join(t for t, _ in self.lines)

    def kinds(self, kind: str) -> list[str]:
        return [t for t, k in self.lines if k == kind]


@pytest.fixture
def ui(isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    front = FakeFrontEnd()
    front.ctl = Controller(front, AppConfig.model_validate({"terminal": {"stop_grace_s": 0.3}}))
    front.ctl.start()
    yield front
    front.ctl.close()


@pytest.fixture
def ai(ui, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    fake = FakeClassifier(decision("web_search", 0.93))
    ui.ctl.jev = fake
    ui.ctl.generator = fake_generator()
    return fake


def test_start_shows_first_state(ui, isolated_home):
    assert ui.states == [RunState.IDLE]
    assert ui.cwd == isolated_home
    assert ui.ctl.ai_status is AiStatus.OFFLINE  # no key in tests
    assert ui.ctl.generator_status == GenStatus.NONE
    assert ui.ctl.ollama_text == "Ollama: off"


def test_empty_line_does_nothing(ui):
    ui.ctl.submit("   ")
    assert ui.lines == [] and ui.ctl.turns.current is None


def test_builtin_cd_changes_cwd(ui, isolated_home):
    (isolated_home / "sub").mkdir()
    ui.ctl.submit("cd sub")
    assert ui.cwd == isolated_home / "sub"
    assert ui.ctl.turns.current.route == "builtin"


def test_builtin_actions_reach_the_front_end(ui):
    ui.ctl.submit("clear")
    assert ui.cleared == 1
    ui.ctl.submit("exit")
    assert ui.closed


def test_shell_command_runs_and_is_summarised(ui):
    ui.ctl.submit("echo hello")
    assert ui.stream.replace("\r", "") == "hello\n"
    assert ui.lines[-1][0].startswith("[exit 0 · ")
    assert ui.states[-3:] == [RunState.IDLE, RunState.RUNNING, RunState.IDLE]
    turn = ui.ctl.turns.current
    assert turn.route == "shell" and turn.result.exit_code == 0
    assert ui.history[-1] == "echo hello"  # listed as run


def test_leading_space_stays_out_of_history(ui):
    ui.started = []
    ui.ctl.submit(" echo quiet")
    assert [c.strip() for c in ui.started] == ["echo quiet"]
    assert ui.history == []


def test_confirm_declined_keeps_the_command(ui, isolated_home):
    (isolated_home / "scratch").mkdir()
    ui.started = []
    ui.ctl.submit("rm -rf scratch")
    assert len(ui.confirms) == 1 and ui.confirms[0].verdict is security.Verdict.CONFIRM
    assert ui.started == []
    assert ui.lines[-1][0] == "cancelled — nothing was run"
    assert ui.input == "rm -rf scratch"
    assert ui.ctl.turns.current.result.note == "cancelled"


def test_confirm_approved_runs(ui, isolated_home):
    (isolated_home / "scratch").mkdir()
    ui.started, ui.approve = [], True
    ui.ctl.submit("rm -rf scratch")
    assert len(ui.confirms) == 1
    assert ui.started == ["rm -rf scratch"]


def test_blocked_command_can_never_be_approved(ui):
    ui.started, ui.approve = [], True  # a front end that says yes to everything
    ui.ctl.submit("rm -rf /")
    assert ui.confirms[0].verdict is security.Verdict.BLOCK
    assert ui.started == [] and ui.handoffs == []
    assert ui.kinds("stderr")[0].startswith("blocked: ")


def test_every_command_passes_the_policy(ui, ai, monkeypatch):
    seen = []
    real = security.validate

    def spy(command, origin, ctx, ai_risk_hint=False):
        seen.append((command, origin))
        return real(command, origin, ctx, ai_risk_hint=ai_risk_hint)

    monkeypatch.setattr(security, "validate", spy)
    ui.started = []
    ui.ctl.submit("echo typed")
    ai.result = decision("shell_request", 0.95)
    ui.ctl.generator._providers["openrouter"].replies = [proposal_json("echo from-ai", "Says.")]
    ui.ctl.submit("say something nice")
    assert seen == [("echo typed", "user"), ("echo from-ai", "ai")]
    assert ui.started == ["echo typed", "echo from-ai"]


def test_full_screen_program_is_handed_off(ui, monkeypatch):
    monkeypatch.setattr(controller_mod, "handoff_reason", lambda *a: "vim")
    ui.ctl.run_shell("echo pretend-vim")
    assert ui.handoffs == [("echo pretend-vim", "vim")]
    assert ui.ctl.job is None


def test_url_goes_to_the_front_end_opener(ui):
    ui.ctl.submit("https://example.org")
    assert ui.opened[0].target == "https://example.org"
    assert ui.lines[-1] == ("opening https://example.org", "system")
    assert ui.ctl.turns.current.result.opened == ["x"]


def test_opener_error_is_shown(ui, monkeypatch):
    def fail(decision):
        raise openers.OpenerError("no browser found")

    monkeypatch.setattr(ui, "open_target", fail)
    ui.ctl.submit("https://example.org")
    assert ui.lines[-1] == ("no browser found", "stderr")


def test_unknown_word_without_jev(ui):
    ui.ctl.submit("nosuchcommand")
    assert "`nosuchcommand` isn't an installed command, file or URL" in ui.text
    assert ui.lines[-1][1] == "warning"
    assert ui.ctl.job is None and ui.states[-1] is RunState.IDLE


def test_jev_web_search(ui, ai):
    ui.ctl.submit("find Raspberry Pi Python tutorials")
    assert "[AI] intent: web_search · 93%" in ui.text
    assert ui.opened[0].search_query == "find Raspberry Pi Python tutorials"
    assert ui.ctl.ai_status is AiStatus.OK
    assert RunState.ROUTING in ui.states and ui.states[-1] is RunState.IDLE


def test_jev_offline(ui, ai):
    ai.result = JevOffline("offline")
    ui.ctl.submit("find something for me please")
    assert ui.ctl.ai_status is AiStatus.OFFLINE
    assert ui.opened == []


def test_ai_proposal_that_changes_things_asks_first(ui, ai):
    ai.result = decision("shell_request", 0.95)
    ui.ctl.generator._providers["openrouter"].replies = [proposal_json("rm notes.txt", "Deletes.")]
    ui.started = []
    ui.ctl.submit("delete my notes file")
    assert "proposed: rm notes.txt" in ui.text
    assert ui.confirms[0].origin == "ai" and ui.started == []
    assert ui.links[-1][1] == f"edit:{ui.ctl.proposal_serial}"
    assert ui.ctl.activate(ui.links[-1][1]) and ui.input == "rm notes.txt"
    assert ui.ctl.generator_status == "openrouter · openrouter/test-model"


def test_low_confidence_chooser_and_number_pick(ui, ai):
    ai.result = decision("web_search", 0.3)
    ui.ctl.submit("something quite vague here")
    assert ui.ctl.choice_count >= 3
    labels = [text.strip() for text, _ in ui.links]
    cancel = next(i for i, label in enumerate(labels, 1) if "Cancel" in label)
    serial = ui.ctl.chooser_serial
    assert ui.ctl.choose_number(cancel)
    assert ui.lines[-1][0] == "cancelled — nothing was run"
    assert ui.ctl.choice_count == 0
    assert not ui.ctl.activate(f"act:{serial}:search")  # used: expired
    assert ui.lines[-1][0] == "that choice has expired — type the request again"


def test_secret_never_reaches_the_ai(ui, ai):
    ui.ctl.submit("upload with token ghp_" + "a" * 36 + " please")
    assert ai.states == []
    assert ui.ctl.turns.current.route == "secret"
    assert ui.ctl.choice_count == len(ui.links) > 0


def test_no_generator_offers_a_chooser(ui, ai):
    ai.result = decision("shell_request", 0.95)
    ui.ctl.generator = fake_generator(
        openrouter=FakeProvider("openrouter", ok=False, reason="no key"),
        anthropic=FakeProvider("anthropic", ok=False, reason="no key"),
    )
    ui.ctl.submit("show the biggest files here")
    assert "No AI generator available." in ui.text
    assert ui.ctl.generator_status == GenStatus.NONE
    assert ui.ctl.choice_count > 0 and ui.confirms == []


def test_generator_failure_is_reported(ui, ai):
    ai.result = decision("shell_request", 0.95)
    for provider in ui.ctl.generator._providers.values():
        provider.replies = [err("offline")]
    ui.ctl.submit("show the biggest files here")
    assert ui.ctl.generator_status == GenStatus.FAILED
    assert ui.lines[-1][1] == "warning" and ui.confirms == []


def test_ask_ai_streams_and_runs_nothing(ui, ai):
    ai.result = decision("ask_ai", 0.95)
    ui.ctl.generator._providers["openrouter"].chunks = ["A PTY ", "is a pseudo-terminal."]
    ui.started = []
    ui.ctl.submit("what is a pty")
    assert ui.stream == "A PTY is a pseudo-terminal."
    assert ui.started == [] and ui.confirms == []
    assert ui.states[-1] is RunState.IDLE


def test_stop_abandons_an_ai_lookup(ui, ai):
    class Stopping(FakeClassifier):
        def classify(self, state):
            ui.ctl.stop()  # the user pressed Stop while Jev was thinking
            return super().classify(state)

    ui.ctl.jev = Stopping(decision("web_search", 0.93))
    ui.ctl.submit("find something for me please")
    assert ui.lines[-1][0] == "cancelled — AI lookup abandoned"
    assert ui.opened == [] and ui.ctl.job is None
    assert ui.states[-1] is RunState.IDLE


def test_line_typed_while_a_command_runs_goes_to_it(ui):
    assert not ui.ctl.feed_stdin("ignored")  # nothing running: an ordinary request

    class Runner:
        def __init__(self):
            self.data = []

        def write_input(self, data):
            self.data.append(data)
            return True

    ui.ctl.runner, ui.ctl.run_state = Runner(), RunState.RUNNING
    assert ui.ctl.feed_stdin("yes")
    ui.ctl.eof()
    assert ui.ctl.runner.data == [b"yes\n", b"\x04"]
    ui.ctl.runner, ui.ctl.run_state = None, RunState.IDLE
    ui.ctl.eof()
    assert ui.closed


def test_apply_config_rebuilds_clients(ui):
    old_jev, old_gen = ui.ctl.jev, ui.ctl.generator
    ui.ctl.apply_config(AppConfig.model_validate({"privacy": {"output_chars": 0}}))
    assert ui.ctl.jev is not old_jev and ui.ctl.generator is not old_gen
    assert old_jev in ui.ctl.retired and old_gen in ui.ctl.retired
    assert ui.ctl.output_tail.limit == 0


def test_controller_never_imports_qt():
    """controller.py and everything it imports load without PySide6 (fresh interpreter)."""
    code = (
        "import sys; import somaari_terminal.controller; "
        "bad = [m for m in sys.modules if m.startswith('PySide6') or '.gui' in m]; "
        "sys.exit(1 if bad else 0)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, cwd=REPO)  # noqa: S603
    assert result.returncode == 0, result.stderr.decode()
