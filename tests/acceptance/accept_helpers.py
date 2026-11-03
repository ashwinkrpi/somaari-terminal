"""Acceptance harness for the acceptance list: the real MainWindow, Jev and generator faked.

`term.submit(text)` types a line into the window the way a user would and reports how it was
routed (the turn's route/source), every security.validate() verdict on the way, and what would
have happened: commands started in the PTY, handoffs to the external terminal, and detached
launches (browser, xdg-open, apps). Nothing is executed: the PTY runner, the terminal handoff
and openers.spawn_detached (tests/conftest.py) are all recorded instead.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field

from generator_fakes import fake_generator
from jev_fakes import FakeClassifier, decision
from PySide6.QtCore import Qt

from somaari_terminal import security
from somaari_terminal.config import AppConfig
from somaari_terminal.gui import main_window as main_window_mod
from somaari_terminal.gui.main_window import MainWindow, RunState
from somaari_terminal.openers import AppRegistry

# Programs the acceptance machine "has" (Firefox is added per test when it matters).
INSTALLED = {"htop", "sudo", "git", "docker", "code", "xdg-open", "gio", "xfce4-terminal"}


@dataclass
class Outcome:
    route: str
    source: str
    checks: list[security.ValidationResult]  # every policy verdict, in order
    started: list[str]  # commands sent to the PTY runner
    handoffs: list[tuple[str, bool]]  # (command, hold) sent to the external terminal
    launches: list[list[str]]  # detached argv (browser, xdg-open, apps)
    text: str  # output of this request only
    dialog: object | None = None  # the open ConfirmDialog, if any

    @property
    def verdict(self) -> security.Verdict | None:
        return self.checks[-1].verdict if self.checks else None

    @property
    def origin(self) -> str | None:
        return self.checks[-1].origin if self.checks else None

    @property
    def executed(self) -> bool:
        return bool(self.started or self.handoffs)


@dataclass
class Term:
    qtbot: object
    win: MainWindow
    jev: FakeClassifier
    handoffs: list = field(default_factory=list)
    started: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    launches: list = field(default_factory=list)

    @property
    def gen(self):
        """The window's fake generator providers by name: script their replies per test."""
        return self.win.generator._providers

    def _mark(self) -> tuple[int, ...]:
        return (
            len(self.win.output.toPlainText()),
            len(self.checks),
            len(self.started),
            len(self.handoffs),
            len(self.launches),
        )

    def _since(self, mark: tuple[int, ...]) -> Outcome:
        out, checks, started, handoffs, launches = mark
        turn = self.win.turns.current
        return Outcome(
            route=turn.route if turn else "",
            source=turn.source if turn else "",
            checks=self.checks[checks:],
            started=self.started[started:],
            handoffs=self.handoffs[handoffs:],
            launches=[argv for argv, _cwd in self.launches[launches:]],
            text=self.win.output.toPlainText()[out:],
            dialog=self.win.confirm_dialog,
        )

    def _settle(self) -> None:
        self.qtbot.waitUntil(lambda: self.win.run_state is RunState.IDLE, timeout=5000)

    def submit(self, text: str) -> Outcome:
        """Type `text` + Enter and wait for routing, AI calls and the policy check to finish."""
        mark = self._mark()
        self.qtbot.keyClicks(self.win.input, text)
        self.qtbot.keyClick(self.win.input, Qt.Key.Key_Return)
        self._settle()
        return self._since(mark)

    def answer_dialog(self, approve: bool) -> Outcome:
        """Click Run once (approve) or Cancel/Close on the open confirmation dialog."""
        mark = self._mark()
        dialog = self.win.confirm_dialog
        assert dialog is not None, "expected a confirmation dialog"
        self.qtbot.waitExposed(dialog)
        button = dialog.run_button if approve else dialog.cancel_button
        assert button is not None, "a blocked command has no Run button"
        with self.qtbot.waitSignal(dialog.finished, timeout=2000):
            self.qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        self._settle()
        return self._since(mark)

    def choose(self, number: int) -> Outcome:
        """Pick chooser option `number`, as pressing its number key on an empty input does."""
        mark = self._mark()
        self.win.choose_number(number)
        self._settle()
        return self._since(mark)


def make_term(qtbot, monkeypatch, launches, installed, cfg: AppConfig | None = None) -> Term:
    win = MainWindow(cfg or AppConfig.model_validate({"terminal": {"stop_grace_s": 0.3}}))
    qtbot.addWidget(win)
    jev = FakeClassifier(decision("web_search", 0.93))
    term = Term(qtbot, win, jev, launches=launches)

    real_validate = security.validate

    def spy(command, origin, ctx, ai_risk_hint=False):
        result = real_validate(command, origin, ctx, ai_risk_hint=ai_risk_hint)
        term.checks.append(result)
        return result

    monkeypatch.setattr(security, "validate", spy)
    monkeypatch.setattr(
        main_window_mod,
        "launch_in_terminal",
        lambda command, cwd, env, terminal, shell, hold=False: term.handoffs.append(
            (command, hold)
        ),
    )
    monkeypatch.setattr(win, "start_command", term.started.append)
    # Applications: only the aliases below, found through the fake `which` (no .desktop scan).
    win.apps = AppRegistry(
        {"firefox": "firefox", "vs code": "code", "code": "code"},
        data_dirs=[],
        which=shutil.which,
    )
    win.jev = jev
    win.generator = fake_generator()
    win.show()
    return term


def chooser_lines(text: str) -> list[str]:
    """The numbered options of the last chooser in `text`."""
    lines = text.rstrip("\n").split("\n")
    out = []
    for line in reversed(lines):
        if not line.startswith("  ") or ") " not in line:
            break
        out.append(line.strip())
    return out[::-1]
