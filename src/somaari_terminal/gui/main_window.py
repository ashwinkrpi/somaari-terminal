"""Main window: output view, prompt + command input, Run/Stop, status bar.

Input goes through router.py: builtins (cd, export, …) → detector (URL, path, search, app,
shell) on the GUI thread, then Jev on the worker pool for anything the detector can't place.
A confident shell_request goes to the generator (worker pool) for one proposed command, which
is shown and then treated like any other command with origin "ai"; ask_ai streams a text
answer and never runs anything. Every shell command goes through security.validate(): allow
runs, confirm asks first (ConfirmDialog), block never runs. Approved commands go to the
terminal handoff (full-screen programs, root shells) or the PTY executor on the worker pool; the
rest open detached via openers. One foreground job (command, Jev lookup or AI answer) at a time.
While a command runs, the input types into it (masked while it reads a password, e.g. sudo).

Each submitted line is a history.Turn: how it was routed and a short result summary. Jev, the
generator and `open …` target resolution see the recent turns via context.py (summaries only),
so "open the main one" after "show the python files" can work. Finished turns are saved
(redacted) on the worker pool. Up/Down recall and the History panel come from the login shell's
own history file (shell_history.py, re-read when it changes); commands that run here are
appended to it. The side panel (History/Favourites) only fills the input or submits it like
typed input; it has no path of its own to the shell. Text holding a likely secret is never sent
to Jev or the generator (router.secret_guard): it gets a local-only chooser.

Choosers (open targets, low confidence, no generator, secret guard) are clickable lines that
also answer to the number keys on an empty input; each only acts on its own options and expires
with the next request. The status bar shows Jev, the generator that answered last, Ollama and
the cwd; it is updated after AI calls, never by pinging cloud services. Only Ollama (when
enabled) is probed, on the worker pool, at most once a minute while the window is shown.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QGuiApplication,
    QHideEvent,
    QKeySequence,
    QShortcut,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from somaari_terminal import (
    __version__,
    completion,
    openers,
    profiling,
    router,
    security,
    shell_history,
)
from somaari_terminal.ai.generator import (
    BAD_PROPOSAL_MESSAGE,
    NO_GENERATOR_MESSAGE,
    Generator,
    GeneratorError,
    OutputTail,
    Proposal,
    answer_input,
)
from somaari_terminal.ai.jev_client import JevClient, jev_available
from somaari_terminal.builtins import Action, BuiltinResult, run_builtin
from somaari_terminal.candidates import Candidate
from somaari_terminal.config import (
    AppConfig,
    ConfigError,
    app_paths,
    get_config,
    save_user_settings,
)
from somaari_terminal.context import (
    build_generator_context,
    build_jev_state,
    recent_paths,
    recent_turns,
)
from somaari_terminal.detector import DetectContext, find_app, find_url
from somaari_terminal.executor import (
    PRIVILEGED_SHELL,
    CommandRunner,
    ExecutorError,
    Stream,
    handoff_reason,
    launch_in_terminal,
)
from somaari_terminal.favourites import FAVOURITES_FILE, Favourites
from somaari_terminal.gui.confirm_dialog import ConfirmDialog
from somaari_terminal.gui.settings_dialog import SettingsDialog
from somaari_terminal.gui.side_panel import SidePanel
from somaari_terminal.gui.terminal_view import (
    THEMES,
    CommandInput,
    OutputKind,
    TerminalView,
    current_host,
    current_user,
    display_path,
    format_prompt,
    resolve_font,
)
from somaari_terminal.gui.worker import JobContext, Worker, WorkerPool
from somaari_terminal.history import (
    OutputSummarizer,
    ResultSummary,
    Turn,
    TurnHistory,
    clip,
)
from somaari_terminal.models import AiRoute, Gate, Intent, RouteDecision
from somaari_terminal.redact import redact_text
from somaari_terminal.session import Session

log = logging.getLogger(__name__)

CHOOSE_SCHEME = "choose"  # target chooser link hrefs: choose:<serial>:<candidate id>
ACTION_SCHEME = "act"  # action choosers: act:<serial>:<router.ChooserOption.action>
EDIT_SCHEME = "edit"  # edit:<serial> puts that AI proposal into the input
STATUS_CHECK_MS = 60_000  # the Ollama probe timer (only when enabled and the window is shown)
MAX_COMPLETIONS_SHOWN = 100
HISTORY_RELOAD_MS = 300  # coalesce a burst of shell-history file changes into one re-read
# somaari-terminal's own builtins: not shell commands, so not written to the shell's history file.
APP_ONLY_BUILTINS = frozenset({"about", "help"})
PANEL_WIDTH = 280  # the History/Favourites panel's starting width (px; the user can drag it)


class RunState(StrEnum):
    IDLE = "Idle"
    RUNNING = "Running"
    ROUTING = "Routing…"  # waiting for Jev
    THINKING = "Thinking…"  # waiting for the generator (proposal or answer)
    STOPPING = "Stopping…"


class AiStatus(StrEnum):
    READY = "Jev ready"  # key present, not called yet (no health pings)
    OK = "Jev ok"
    OFFLINE = "Jev offline"
    ERROR = "Jev error"
    OFF = "Jev off"  # disabled in config (router.ai_routing, jev.enabled, privacy.allow_cloud)


class GenStatus(StrEnum):
    READY = "ready"  # a provider looks usable (key / Ollama up); not called yet
    NONE = "none available"
    FAILED = "failed"  # every provider tried failed last time
    CHECKING = "checking…"  # only Ollama could serve; its probe hasn't answered yet


class MainWindow(QMainWindow):
    command_submitted = Signal(str)
    stop_requested = Signal()

    def __init__(self, config: AppConfig | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._config = config or get_config()
        ui = self._config.ui
        self.setWindowTitle("somaari-terminal")
        self.resize(900, 560)
        # Before any child exists: sizes (e.g. the side panel's button row) use the theme.
        self._apply_theme(ui.theme)

        self._user = current_user()
        self._host = current_host()
        self.session = Session.create()
        self._job: Worker | None = None
        self._job_command = ""
        self._runner: CommandRunner | None = None  # the running shell command (takes input)
        self._timing: profiling.InputTimer | None = None  # --profile: the line being handled
        self.pool = WorkerPool(parent=self)
        self.apps = openers.AppRegistry.from_config(self._config.applications)
        # Read the .desktop files off the GUI thread so the first `open X` stays fast.
        self.pool.start(Worker(lambda ctx: self.apps.warm(), name="app-index"))
        # Load the bash parser off the GUI thread too; the first command then validates fast.
        self.pool.start(Worker(lambda ctx: security.warm(), name="parser"))
        self.settings_dialog: SettingsDialog | None = None
        self.confirm_dialog: ConfirmDialog | None = None
        self.file_dialog: QFileDialog | None = None
        self.jev = JevClient(self._config)
        self.generator = Generator(self._config)
        self._retired: list = []  # clients replaced by a settings change; closed at exit
        self._chooser: dict[str, Candidate] = {}  # the current target chooser, by candidate id
        self._actions: dict[str, router.ChooserOption] = {}  # the current action chooser
        self._choice_keys: list[str] = []  # hrefs of the open chooser, in number-key order
        self._chooser_serial = 0
        self._action_request = ""  # the request behind the current action chooser
        self._chooser_ai: AiRoute | None = None  # Jev's answer behind it (risk hint)
        self._ollama_checking = False
        self._proposal = ""  # the last AI-proposed command (Alt+E / edit link)
        self._proposal_serial = 0
        self._output_tail = OutputTail(self._config.privacy.output_chars)  # "summarise that"
        hist, history_dir = self._config.history, app_paths().history_dir
        self.turns = TurnHistory(hist.max_turns, history_dir if hist.persist else None)
        # The login shell's history file (shell_history.py): found now (a few small rc files,
        # read once), its contents read on the pool.
        self.shell_history = shell_history.locate(hist.shell_history_file, self.session.env)
        self._shell_entries: list[str] = []  # what the file holds (+ commands run since)
        self._session_lines: list[str] = []  # lines typed here: recall keeps those not in it
        self._run_unsaved: list[str] = []  # run here but not written (saving off / no file)
        self._unrecorded = False  # the current line was typed with a leading space
        self._history_serial = 0  # commands recorded so far: a read older than that is stale
        self._history_writer = shell_history.Appender()
        self._history_watch = QFileSystemWatcher(self)  # inotify: no polling
        self._history_reload = QTimer(self)
        self._history_reload.setSingleShot(True)
        self._history_reload.setInterval(HISTORY_RELOAD_MS)
        self.favourites = Favourites(app_paths().data_dir / FAVOURITES_FILE)
        self.favourites.load()  # small file, read once

        font = resolve_font(ui.font_family, ui.font_size)
        self.output = TerminalView(ui.theme, self._config.terminal.scrollback_lines)
        self.output.setFont(font)
        self.prompt_label = QLabel()
        self.prompt_label.setObjectName("prompt")
        self.prompt_label.setFont(font)
        self.input = CommandInput()
        self.input.setFont(font)
        self.input.setMinimumWidth(260)  # long cwd prompts must not squeeze the input away
        self.output.set_key_target(self.input)
        # "&" = underlined mnemonic (Alt+letter). Alt+E is taken by the input (edit proposal).
        self.run_button = QPushButton("&Run")
        self.run_button.setToolTip("Run the command (Enter or Alt+R)")
        self.stop_button = QPushButton("&Stop")
        self.stop_button.setToolTip("Stop the running command (Ctrl+C or Alt+S)")
        self.settings_button = QPushButton("Se&ttings")
        self.settings_button.setToolTip("Settings (Ctrl+, or Alt+T)")
        self.about_button = QPushButton("&About")
        self.about_button.setToolTip(
            "Version, developer and debug info (Alt+A) · `about copy` copies the debug info"
        )
        self.panel_button = QPushButton("&Panel ◨")
        self.panel_button.setCheckable(True)
        self.panel_button.setToolTip(
            "Show or hide History and Favourites (Ctrl+B or Alt+P)\n"
            "Ctrl+2 History · Ctrl+3 Favourites · Ctrl+4 output\n"
            "Ctrl+1 or Esc back to the command box · F6 cycle"
        )
        self.panel = SidePanel(self.favourites, hist.panel_commands, self)
        self.status_label = QLabel()
        self.ai_label = QLabel()
        self.gen_label = QLabel()
        self.ollama_label = QLabel()
        self.cwd_label = QLabel()
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(STATUS_CHECK_MS)
        self._status_timer.timeout.connect(self.check_ollama)

        input_row = QHBoxLayout()
        input_row.addWidget(self.prompt_label)
        input_row.addWidget(self.input, 1)
        input_row.addWidget(self.run_button)
        input_row.addWidget(self.stop_button)
        layout = QVBoxLayout()
        layout.setContentsMargins(6, 6, 6, 0)
        layout.addWidget(self.output, 1)
        layout.addLayout(input_row)
        central = QWidget()
        central.setLayout(layout)
        self.setCentralWidget(central)
        bar = self.statusBar()
        bar.addWidget(self.status_label)
        bar.addWidget(self.ai_label)
        bar.addWidget(self.gen_label)
        bar.addWidget(self.ollama_label)
        bar.addWidget(self.cwd_label, 1)
        bar.addPermanentWidget(self.panel_button)
        bar.addPermanentWidget(self.settings_button)
        bar.addPermanentWidget(self.about_button)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.panel)
        # Only takes effect once the window is laid out; before show() it is ignored.
        QTimer.singleShot(
            0, lambda: self.resizeDocks([self.panel], [PANEL_WIDTH], Qt.Orientation.Horizontal)
        )
        self.panel.setVisible(ui.side_panel)
        self.panel_button.setChecked(ui.side_panel)
        # Window-wide keys. Tab in the input is completion, so F6 / Ctrl+1–3 move between areas.
        for keys, slot in (
            ("Ctrl+B", self.toggle_panel),
            ("Ctrl+,", self.open_settings),
            ("F1", lambda: self.run_from_panel("help")),
            ("Ctrl+1", self.focus_input),
            ("Ctrl+2", lambda: self.focus_panel(0)),
            ("Ctrl+3", lambda: self.focus_panel(1)),
            ("Ctrl+4", self.focus_output),
            ("F6", lambda: self.cycle_focus(1)),
            ("Shift+F6", lambda: self.cycle_focus(-1)),
        ):
            QShortcut(QKeySequence(keys), self).activated.connect(slot)

        self.input.submitted.connect(self._on_submit)
        self.input.stop_requested.connect(self.stop_requested)
        self.input.clear_requested.connect(self.output.clear)
        self.input.clear_requested.connect(self._expire_chooser)
        self.input.copy_requested.connect(self.copy_selection)
        self.output.copy_requested.connect(self.copy_selection)
        self.output.leave_requested.connect(self.focus_input)
        self.output.link_activated.connect(self._on_link)
        self.input.eof_requested.connect(self._on_eof)
        self.input.edit_requested.connect(self.edit_proposal)
        self.input.choice_selected.connect(self.choose_number)
        self.input.tab_pressed.connect(self.complete_input)
        self.input.max_history = hist.max_commands
        self.input.history_added.connect(self._on_recall_added)
        self._history_watch.fileChanged.connect(self._history_reload.start)
        self._history_watch.directoryChanged.connect(self._history_reload.start)
        self._history_reload.timeout.connect(self.reload_shell_history)
        self.reload_shell_history()
        self.panel.insert_requested.connect(self.insert_command)
        self.panel.run_requested.connect(self.run_from_panel)
        self.panel.copy_requested.connect(lambda text: QGuiApplication.clipboard().setText(text))
        self.panel.changed.connect(self._save_favourites)
        self.panel.leave_requested.connect(self.focus_input)
        self.panel_button.clicked.connect(lambda: self.toggle_panel())
        self.run_button.clicked.connect(lambda: self.input.submit())
        self.stop_button.clicked.connect(lambda: self.stop_requested.emit())
        self.stop_requested.connect(self._on_stop)
        self.settings_button.clicked.connect(self.open_settings)
        self.about_button.clicked.connect(lambda: self.run_from_panel("about"))

        self.set_cwd(self.session.cwd)
        self.set_run_state(RunState.IDLE)
        self.set_ai_status(self._initial_ai_status())
        self._init_generator_status()
        self.output.append_line(
            f"somaari-terminal {__version__} — type a shell command, `help` (F1) or `about`.",
            OutputKind.SYSTEM,
        )
        self.input.setFocus()

    # --- state -----------------------------------------------------------------------------

    @property
    def run_state(self) -> RunState:
        return RunState(self.status_label.text())

    def set_run_state(self, state: RunState) -> None:
        self.status_label.setText(state.value)
        self.input.set_stdin_mode(state in (RunState.RUNNING, RunState.STOPPING))
        self.stop_button.setEnabled(
            state in (RunState.RUNNING, RunState.ROUTING, RunState.THINKING)
        )

    @property
    def ai_status(self) -> AiStatus:
        return AiStatus(self.ai_label.text().removeprefix("AI: "))

    def set_ai_status(self, status: AiStatus) -> None:
        self.ai_label.setText(f"AI: {status.value}")

    def _initial_ai_status(self) -> AiStatus:
        ok, reason = jev_available(self._config)
        if ok:
            return AiStatus.READY
        return AiStatus.OFFLINE if reason == "no key" else AiStatus.OFF

    @property
    def generator_status(self) -> str:
        return self.gen_label.text().removeprefix("Generator: ")

    def set_generator_status(self, text: str) -> None:
        """A GenStatus, or `provider · model` of the provider that answered last."""
        self.gen_label.setText(f"Generator: {text}")

    def set_ollama_status(self, status: tuple[bool, str] | None) -> None:
        """None = off (never contacted); (ok, reason) from the probe or a generator attempt."""
        if status is None:
            self.ollama_label.setText("Ollama: off")
        elif status[0]:
            self.ollama_label.setText("Ollama: ok")
        else:
            self.ollama_label.setText("Ollama not running")

    def _init_generator_status(self) -> None:
        """From config and keys only; Ollama's state comes from its probe (check_ollama)."""
        enabled = self._config.ollama.enabled
        if self.generator.cloud_ready():
            self.set_generator_status(GenStatus.READY)
        else:
            self.set_generator_status(GenStatus.CHECKING if enabled else GenStatus.NONE)
        if enabled:
            self.ollama_label.setText("Ollama: …")
        else:
            self.set_ollama_status(None)

    def check_ollama(self) -> None:
        """Probe Ollama on the worker pool (on show, then ≤1/min). Nothing if it is off."""
        if not self._config.ollama.enabled or self._ollama_checking:
            return
        if not self.isVisible() or self.isMinimized():
            return
        generator = self.generator
        worker = Worker(lambda ctx: generator.ollama_status(), name="ollama-status")
        worker.signals.finished.connect(self._on_ollama_status)
        worker.signals.done.connect(lambda: setattr(self, "_ollama_checking", False))
        self._ollama_checking = True
        self.pool.start(worker)

    def _on_ollama_status(self, status: tuple[bool, str] | None) -> None:
        self.set_ollama_status(status)
        current = self.generator_status
        if current in (GenStatus.CHECKING, GenStatus.NONE, GenStatus.READY):
            ready = bool(status and status[0]) or self.generator.cloud_ready()
            self.set_generator_status(GenStatus.READY if ready else GenStatus.NONE)

    def _note_generator_attempts(self, attempts) -> None:
        """Ollama's state as a generator call just saw it (no extra request)."""
        for attempt in attempts:
            if attempt.provider != "ollama":
                continue
            if attempt.kind == "ok":
                self.set_ollama_status((True, "ok"))
            elif attempt.kind in ("offline", "unavailable") and self._config.ollama.enabled:
                self.set_ollama_status((False, attempt.detail))

    def _on_generator_error(self, error: GeneratorError) -> None:
        self._note_generator_attempts(error.attempts)
        tried = [a for a in error.attempts if a.kind != "unavailable"]
        self.set_generator_status(GenStatus.FAILED if tried else GenStatus.NONE)

    def _update_timer(self) -> None:
        if self._config.ollama.enabled and self.isVisible():
            self._status_timer.start()
        else:
            self._status_timer.stop()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        self._update_timer()
        self.check_ollama()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 (Qt override)
        super().hideEvent(event)
        self._status_timer.stop()

    @property
    def cwd(self) -> Path:
        return self.session.cwd

    def set_cwd(self, cwd: Path) -> None:
        self.prompt_label.setText(format_prompt(self._user, self._host, cwd, Path.home()))
        self.cwd_label.setText(display_path(cwd, Path.home()))

    # --- actions ---------------------------------------------------------------------------

    def _on_submit(self, command: str) -> None:
        if self.input.stdin_mode and self._runner is not None:
            self._send_input(self._runner, command)
            return
        stamp = f"[{datetime.now():%H:%M:%S}] " if self._config.ui.timestamps else ""
        self.output.append_line(f"{stamp}{self.prompt_label.text()} {command}", OutputKind.PROMPT)
        self.command_submitted.emit(command)
        if not command.strip():
            return
        self._expire_chooser()  # a new request makes earlier choices stale
        if self._job is not None:
            self.output.append_line(
                f"busy: `{self._job_command}` is still running — press Stop or Ctrl+C first",
                OutputKind.WARNING,
            )
            self.input.setText(command)  # refuse, but keep what they typed
            return
        self._timing = profiling.start_input()
        # ` cmd` (typed with a leading space) and whatever it leads to stay out of history.
        self._unrecorded = not shell_history.should_save(command)
        self._begin_turn(command)
        ctx = DetectContext.create(self.session.cwd, self.session.env, self._config, self.apps)
        outcome = router.route_local(command, self.session, self.input.history, ctx)
        self._time_step("route")
        if outcome is None:
            self.route_with_ai(command.strip())
        elif outcome.builtin is not None:
            self._note_route("builtin", "user")
            if command.split()[0] not in APP_ONLY_BUILTINS:
                self._record_command(command)
            self._show_builtin(outcome.builtin)
        elif outcome.decision is not None:
            self._note_route(outcome.decision.intent.value, outcome.decision.source)
            self._carry_out(outcome.decision, command)
        self._finish_timing()

    def _send_input(self, runner: CommandRunner, line: str) -> None:
        """A line typed while a command runs goes to it, never to the router or history.

        The terminal echoes it (or, for a password, doesn't); it is not logged or saved.
        """
        if not runner.write_input(line.encode() + b"\n"):
            self.output.append_line("input not delivered to the command", OutputKind.WARNING)

    def _on_eof(self) -> None:
        """Ctrl+D on an empty line: end of input for a running command, else close the window."""
        if self._runner is not None:
            self._runner.write_input(b"\x04")
        elif self._job is None:
            self.close()

    def _carry_out(self, decision: RouteDecision, typed: str) -> None:
        if decision.intent is Intent.SHELL:
            # Only detector decisions reach here with SHELL: the command is what was typed.
            self.run_shell(decision.command or typed)
        elif decision.intent is Intent.UNKNOWN:
            if decision.reason:
                self.output.append_line(decision.reason, OutputKind.STDERR)
        elif decision.intent is Intent.HELP:
            self._run_builtin("help")
        else:
            try:
                self._open(decision)
            except openers.OpenerError as e:
                self.output.append_line(str(e), OutputKind.STDERR)

    # --- Jev ---------------------------------------------------------------------------------

    def route_with_ai(self, text: str) -> None:
        """Ask Jev on the worker pool; the GUI stays responsive and Stop cancels the wait.

        Text holding a likely secret never leaves the machine: a local-only chooser instead.
        """
        if router.secret_guard(text) is not None:
            self._note_route("secret", "user")
            self._show_secret_guard(text)
            return
        ok, reason = jev_available(self._config)
        if not ok:
            self._on_ai_routed(router.unavailable(reason), text=text)
            return
        cwd, env, cfg, apps, client, generator = (
            self.session.cwd,
            dict(self.session.env),
            self._config,
            self.apps,
            self.jev,
            self.generator,
        )
        turns = self._previous_turns()

        def job(ctx: JobContext) -> tuple[router.RouteOutcome, bool, tuple[bool, str] | None]:
            state = build_jev_state(text, cwd, env, cfg, apps, recent_turns(turns, cfg))
            gatherer = router.make_gatherer(cwd, env, cfg, apps, recent_paths(turns))
            generator_ok, _ = generator.available()  # config/keys; may probe local Ollama
            # Why there is none, when Ollama is on (the probe above is cached: no new request).
            ollama = None if generator_ok else generator.ollama_status()
            outcome = router.route_ai(text, state, client, cfg, gatherer, generator_ok)
            return outcome, generator_ok, ollama

        worker = Worker(job, name="jev")
        worker.signals.finished.connect(lambda result: self._on_ai_routed(*result, text=text))
        worker.signals.failed.connect(self._on_ai_failed)
        worker.signals.done.connect(lambda: self._on_job_done(worker))
        self._job = worker
        self._job_command = text
        self.set_run_state(RunState.ROUTING)
        self.pool.start(worker)
        self._time_step("routing shown")

    def _on_ai_routed(
        self,
        outcome: router.RouteOutcome,
        generator_ok: bool = True,
        ollama: tuple[bool, str] | None = None,
        text: str = "",
    ) -> None:
        self._time_step("jev")
        if ollama is not None:
            self.set_ollama_status(ollama)
        if outcome.kind is router.OutcomeKind.UNAVAILABLE:
            self._note_route("unavailable", "user")
            off = outcome.error_kind in ("disabled", "cloud off")
            self.set_ai_status(AiStatus.OFF if off else AiStatus.OFFLINE)
            if text and len(text.split()) == 1:
                self.output.append_line(
                    f"`{text}` isn't an installed command, file or URL", OutputKind.STDERR
                )
            self.output.append_line(outcome.message, OutputKind.WARNING)
            return
        if outcome.kind is router.OutcomeKind.ERROR or outcome.ai is None:
            self._note_route("error", "jev")
            self.set_ai_status(AiStatus.ERROR)
            self.output.append_line(
                outcome.message or router.BAD_DECISION_MESSAGE, OutputKind.STDERR
            )
            return
        self.set_ai_status(AiStatus.OK)
        if not generator_ok:
            self.set_generator_status(GenStatus.NONE)
        ai = outcome.ai
        self._note_route(ai.jev_intent if ai.gate is Gate.ACT else "not sure", "jev")
        for line in router.decision_lines(ai, outcome, self._config.ui.show_decisions):
            self.output.append_line(line, OutputKind.SYSTEM)
        if ai.gate is Gate.ACT:
            if outcome.no_generator:
                if ollama is not None and not ollama[0]:
                    self.output.append_line(ollama[1], OutputKind.WARNING)  # Part E
                self._show_no_generator(text)
                return
            if ai.intent is Intent.SHELL:
                self.generate_command(text, ai)
                return
            if ai.intent is Intent.ASK_AI:
                self.answer(text)
                return
            if outcome.decision is not None:
                self._carry_out(outcome.decision, text)
            elif outcome.choices:
                self._show_target_choices(outcome.choices)
            elif outcome.note:
                self.output.append_line(outcome.note, OutputKind.SYSTEM)
            else:
                self.output.append_line(
                    f"{router.CHOICE_LABELS[ai.jev_intent]}: arrives in a later stage — "
                    "type the command, path or URL for now.",
                    OutputKind.SYSTEM,
                )
            return
        if ai.gate is Gate.UNSURE:
            self.output.append_line(router.UNSURE_MESSAGE, OutputKind.SYSTEM)
        self._show_low_confidence(text, ai, generator_ok)

    # --- target chooser --------------------------------------------------------------------

    def _show_target_choices(self, choices: tuple[Candidate, ...]) -> None:
        """Clickable lines. Only ids in this chooser's own map can ever be opened from it."""
        self._expire_chooser()
        self._chooser_serial += 1
        self._chooser = {c.id: c for c in choices}
        self.output.append_line(router.CHOOSE_TARGET_MESSAGE, OutputKind.SYSTEM)
        hrefs = []
        for i, candidate in enumerate(choices, 1):
            href = f"{CHOOSE_SCHEME}:{self._chooser_serial}:{candidate.id}"
            self.output.append_link(f"  {i}) {candidate.display}", href)
            hrefs.append(href)
        self._set_choice_keys(hrefs)

    def _show_actions(
        self,
        text: str,
        options: list[router.ChooserOption],
        header: str,
        header_kind: OutputKind = OutputKind.SYSTEM,
        ai: AiRoute | None = None,
    ) -> None:
        """An action chooser for `text`: numbered clickable options, number keys too."""
        self._expire_chooser()
        self._chooser_serial += 1
        self._actions = {o.action: o for o in options}
        self._action_request = text
        self._chooser_ai = ai
        self.output.append_line(header, header_kind)
        hrefs = []
        for i, option in enumerate(options, 1):
            href = f"{ACTION_SCHEME}:{self._chooser_serial}:{option.action}"
            self.output.append_link(f"  {i}) {option.label}", href)
            hrefs.append(href)
        self._set_choice_keys(hrefs)

    def _show_low_confidence(self, text: str, ai: AiRoute, generator_ok: bool) -> None:
        """Part E: Run as shell / Web search / Open file… / Open URL / Launch app / Ask AI /
        Cancel, ranked by Jev's probabilities; URL/app only when the text names one."""
        ctx = DetectContext.create(self.session.cwd, self.session.env, self._config, self.apps)
        options = router.chooser_options(
            ai, url=find_url(text, ctx), app=find_app(text, ctx), generator_ok=generator_ok
        )
        self._show_actions(text, options, router.CHOOSE_ACTION_MESSAGE, ai=ai)

    def _set_choice_keys(self, hrefs: list[str]) -> None:
        self._choice_keys = hrefs[:9]
        self.input.choice_count = len(self._choice_keys)

    def choose_number(self, number: int) -> None:
        """Number key n on an empty input = clicking option n of the open chooser."""
        if 1 <= number <= len(self._choice_keys):
            self._on_link(self._choice_keys[number - 1])

    def _on_link(self, href: str) -> None:
        scheme, _, rest = href.partition(":")
        serial, _, key = rest.partition(":")
        if scheme == EDIT_SCHEME:
            if serial == str(self._proposal_serial) and self._proposal:
                self.edit_proposal()
            else:
                self.output.append_line("that proposal has expired", OutputKind.SYSTEM)
            return
        current = serial == str(self._chooser_serial)
        if scheme == ACTION_SCHEME and current and key in self._actions:
            self._run_action(key)
            return
        candidate = self._chooser.get(key) if current else None
        if scheme != CHOOSE_SCHEME or candidate is None:
            self.output.append_line(
                "that choice has expired — type the request again", OutputKind.SYSTEM
            )
            return
        self._expire_chooser()
        self._note_route(candidate.kind, "user")
        self._carry_out(router.candidate_decision(candidate), "")
        self.input.setFocus()

    def _expire_chooser(self) -> None:
        self._chooser = {}
        self._actions = {}
        self._action_request = ""
        self._chooser_ai = None
        self._set_choice_keys([])

    def _show_no_generator(self, text: str) -> None:
        """ "No AI generator available." + web search / type it myself / cancel."""
        options = [router.ChooserOption(k, v) for k, v in router.NO_GENERATOR_ACTIONS.items()]
        self._show_actions(text, options, router.NO_GENERATOR_MESSAGE, OutputKind.WARNING)

    def _show_secret_guard(self, text: str) -> None:
        """Run as typed (user origin, policy-checked) / edit / cancel — nothing goes to AI."""
        options = [router.ChooserOption(k, v) for k, v in router.SECRET_ACTIONS.items()]
        self._show_actions(text, options, router.SECRET_MESSAGE, OutputKind.WARNING)

    def _run_action(self, action: str) -> None:
        option, text, ai = self._actions[action], self._action_request, self._chooser_ai
        self._expire_chooser()
        if action in ("shell", "generate", "ask") and self._job is not None:
            self.output.append_line(
                f"busy: `{self._job_command}` is still running — press Stop or Ctrl+C first",
                OutputKind.WARNING,
            )
            return
        if action != "cancel":
            self._note_route(action, "user")
        if action == "search":
            query = router.web_query(text, self._config.search.prefixes)
            decision = RouteDecision(intent=Intent.WEB_SEARCH, source="user", search_query=query)
            self._carry_out(decision, text)
        elif action == "type":
            self.input.setText(text)
            self.output.append_line("type the command you want and press Enter", OutputKind.SYSTEM)
        elif action == "shell":
            # Exactly what was typed, as the user's own command: the user-origin policy applies.
            self.run_shell(text, "user")
        elif action == "generate":
            self.generate_command(text, ai)
        elif action == "ask":
            self.answer(text)
        elif action == "file":
            self.pick_file()
        elif action == "url":
            self._carry_out(RouteDecision(intent=Intent.URL, source="user", target=option.arg), "")
        elif action == "app":
            decision = RouteDecision(
                intent=Intent.APPLICATION, source="user", application=option.arg
            )
            self._carry_out(decision, "")
        else:
            self.output.append_line("cancelled — nothing was run", OutputKind.SYSTEM)
        self.input.setFocus()

    def pick_file(self) -> None:
        """ "Open file…": a file dialog in the current folder; the pick opens like `open <path>`."""
        dialog = QFileDialog(self, "Open file", str(self.session.cwd))
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.fileSelected.connect(self._on_file_picked)
        dialog.finished.connect(lambda _code: self._on_file_dialog_closed(dialog))
        self.file_dialog = dialog
        dialog.open()

    def _on_file_picked(self, path: str) -> None:
        if path:
            self._carry_out(RouteDecision(intent=Intent.FILE, source="user", target=path), "")

    def _on_file_dialog_closed(self, dialog: QFileDialog) -> None:
        if self.file_dialog is dialog:
            self.file_dialog = None
        dialog.deleteLater()
        self.input.setFocus()

    # --- generator -------------------------------------------------------------------------

    def _start_ai_job(self, worker: Worker, text: str) -> None:
        worker.signals.done.connect(lambda: self._on_job_done(worker))
        self._job = worker
        self._job_command = text
        self.set_run_state(RunState.THINKING)
        self.pool.start(worker)
        self._time_step("thinking shown")

    def generate_command(self, text: str, ai: AiRoute | None) -> None:
        """Ask the generator for one command (worker pool); then the normal policy path."""
        recent = recent_turns(self._previous_turns(), self._config)
        gen_ctx = build_generator_context(text, self.session.cwd, self._config, recent)
        generator, cancel = self.generator, threading.Event()

        def job(ctx: JobContext) -> Proposal | GeneratorError:
            try:
                return generator.generate_command(gen_ctx, cancel)
            except GeneratorError as e:
                return e

        worker = Worker(job, name="generator", on_cancel=cancel.set)
        worker.signals.finished.connect(lambda result: self._on_proposal(result, ai, text))
        worker.signals.failed.connect(self._on_generator_failed)
        self._start_ai_job(worker, text)

    def _on_proposal(
        self, result: Proposal | GeneratorError, ai: AiRoute | None, text: str = ""
    ) -> None:
        self._time_step("proposal")
        if isinstance(result, GeneratorError):
            self._show_generator_error(result, text)
            return
        self._note_generator_attempts(result.attempts)
        self.set_generator_status(f"{result.provider} · {result.model}")
        self.output.append_line(router.format_proposal(result), OutputKind.AI)
        if result.cannot:
            self._note(clip(result.explanation or "cannot", 200))
            return
        self._proposal = result.command
        self._proposal_serial += 1
        self.output.append_link("  edit instead (Alt+E)", f"{EDIT_SCHEME}:{self._proposal_serial}")
        hint = router.risk_hint(ai) if ai is not None else False
        self.run_shell(result.command, "ai", ai_risk_hint=hint)

    def _show_generator_error(self, error: GeneratorError, text: str) -> None:
        """Part E: no generator → message + chooser; bad JSON twice → router error (red);
        providers down / Ollama not running → amber. Nothing runs."""
        self._on_generator_error(error)
        self._note("AI generator failed")
        if error.message == NO_GENERATOR_MESSAGE and text:
            self._show_no_generator(text)
            return
        kind = OutputKind.STDERR if error.message == BAD_PROPOSAL_MESSAGE else OutputKind.WARNING
        self.output.append_line(error.message, kind)

    def _on_generator_failed(self, message: str) -> None:
        # generate_command/answer report provider failures themselves; this is a bug.
        self.output.end_stream()
        self.output.append_line(BAD_PROPOSAL_MESSAGE, OutputKind.STDERR)

    def edit_proposal(self) -> None:
        """Alt+E / the edit link: the last proposal goes into the input to change and send.

        Sent from the input it is the user's own command (user-origin policy): they read it.
        """
        if not self._proposal:
            return
        self.input.setText(self._proposal)
        self.input.setFocus()

    def answer(self, text: str) -> None:
        """ask_ai: stream a text answer into the view. There is no execution path here."""
        recent = recent_turns(self._previous_turns(), self._config)
        prompt = answer_input(text, self._output_tail.text, self._config, recent)
        self._note("answered by AI (answer not kept)")
        generator, cancel = self.generator, threading.Event()

        def job(ctx: JobContext) -> str | GeneratorError | None:
            """Returns `provider · model` that answered, the error, or None (cancelled)."""
            via = None
            try:
                for event in generator.answer(prompt, cancel):
                    if ctx.cancelled:
                        return via
                    if event.kind == "header":
                        via = f"{event.provider} · {event.model}"
                        ctx.emit(f"[AI via {via}]", OutputKind.SYSTEM)
                    elif event.kind == "text":
                        ctx.emit(event.text, OutputKind.AI)
                    else:
                        ctx.emit(event.text, OutputKind.STDERR)
            except GeneratorError as e:
                return e
            return via

        worker = Worker(job, name="answer", on_cancel=cancel.set)
        worker.signals.output.connect(
            lambda chunk, kind: self._on_answer_output(worker, chunk, kind)
        )
        worker.signals.finished.connect(lambda result: self._on_answer_done(result, text))
        worker.signals.failed.connect(self._on_generator_failed)
        self._start_ai_job(worker, text)

    def _on_answer_output(self, worker: Worker, text: str, kind: str) -> None:
        if worker is not self._job:
            return  # stopped: drop anything still in flight
        self._time_step("first token" if kind == OutputKind.AI else "answer header")
        if kind == OutputKind.AI:
            self.output.feed(text, OutputKind.AI)
            return
        self.output.end_stream()
        self.output.append_line(
            text, OutputKind.AI if kind == OutputKind.SYSTEM else OutputKind.STDERR
        )
        if kind == OutputKind.SYSTEM and not self.output.at_line_start():
            self.output.append("\n")

    def _on_answer_done(self, result: str | GeneratorError | None, text: str) -> None:
        if isinstance(result, GeneratorError):
            self.output.end_stream()
            self._show_generator_error(result, text)
        elif result:
            self.set_generator_status(result)

    def _on_ai_failed(self, message: str) -> None:
        # route_ai maps Jev failures itself; this is an unexpected bug (already logged).
        self.set_ai_status(AiStatus.ERROR)
        self.output.append_line(router.BAD_DECISION_MESSAGE, OutputKind.STDERR)

    def run_shell(
        self, command: str, origin: security.Origin = "user", ai_risk_hint: bool = False
    ) -> None:
        """The one way into the shell: policy check, then confirmation if needed, then run.

        `ai_risk_hint` (Jev judged the request destructive) can only raise allow → confirm.
        """
        ctx = security.SecurityContext.create(
            self.session.cwd, self.session.env, self._config.security
        )
        result = security.validate(command, origin, ctx, ai_risk_hint=ai_risk_hint)
        self._time_step("policy")
        self._note_command(command)
        if result.verdict is security.Verdict.ALLOW:
            self._dispatch(result)
            return
        if result.verdict is security.Verdict.BLOCK:
            self._note("blocked")
            self.output.append_line(f"blocked: {result.reasons[0]}", OutputKind.STDERR)
        dialog = ConfirmDialog(result, self, self.output.font())
        dialog.finished.connect(lambda code: self._on_confirm_finished(dialog, code))
        self.confirm_dialog = dialog
        dialog.open()
        self._time_step("confirm shown")

    def _on_confirm_finished(self, dialog: ConfirmDialog, code: int) -> None:
        self.confirm_dialog = None
        dialog.deleteLater()
        result = dialog.result
        if result.verdict is security.Verdict.CONFIRM:
            if code == ConfirmDialog.DialogCode.Accepted:
                self._dispatch(result)
            else:
                self._note("cancelled")
                self.output.append_line("cancelled — nothing was run", OutputKind.SYSTEM)
                self.input.setText(result.command)  # keep it so it can be edited
        self.input.setFocus()
        self._finish_timing()

    def _dispatch(self, result: security.ValidationResult) -> None:
        """Run a command the policy allowed or the user approved."""
        command, term = result.command, self._config.terminal
        self._record_command(command)
        # sudo… runs here (password typed into the input) unless configured to hand off; only
        # full-screen programs, also under sudo, and root shells need a real terminal.
        reason = (
            "privileged"
            if result.privileged and term.privileged_in_handoff
            else handoff_reason(command, term.handoff_programs, term.handoff_programs_no_args)
        )
        if reason:
            self.hand_off(command, reason)
        else:
            self.start_command(command)

    def _open(self, decision: RouteDecision) -> None:
        cfg, cwd, env = self._config, self.session.cwd, self.session.env
        if decision.intent is Intent.URL and decision.target:
            openers.open_url(decision.target, cfg.browser, cwd, env)
            self._note_opened(decision.target)
            note = f"opening {decision.target}"
        elif decision.intent in (Intent.FILE, Intent.DIRECTORY) and decision.target:
            path = Path(decision.target)
            openers.open_path(path, cwd, env)
            self._note_opened(str(path if path.is_absolute() else cwd / path))
            note = f"opening {display_path(path, Path.home())}"
        elif decision.intent is Intent.APPLICATION and decision.application:
            app = self.apps.find(decision.application)
            if app is None:
                raise openers.OpenerError(f"{decision.application} is not installed")
            openers.launch_app(app, cwd, env)
            self._note_opened(app.name)
            note = f"launching {app.name}"
        elif decision.intent is Intent.WEB_SEARCH and decision.search_query:
            openers.web_search(decision.search_query, cfg.search, cfg.browser, cwd, env)
            self._note("searched the web")
            note = f"searching {cfg.search.engine}: {decision.search_query}"
        else:
            raise openers.OpenerError(f"can't open {decision.intent.value} yet")
        self._time_step("launched")
        self.output.append_line(note, OutputKind.SYSTEM)

    def _run_builtin(self, command: str) -> bool:
        result = run_builtin(command, self.session, self.input.history)
        if result is None:
            return False
        self._show_builtin(result)
        return True

    def _show_builtin(self, result: BuiltinResult) -> None:
        turn = self.turns.current
        if turn is not None and result.lines:
            turn.result = ResultSummary(
                head=[clip(redact_text(t), 200) for t, _ in result.lines[:3]],
                lines=len(result.lines),
            )
        for text, kind in result.lines:
            self.output.append_line(text, OutputKind(kind))
        if result.cwd_changed:
            self.set_cwd(self.session.cwd)
        if result.action is Action.CLEAR:
            self.output.clear()
        elif result.action is Action.EXIT:
            self.close()
        elif result.action is Action.COPY:
            QGuiApplication.clipboard().setText(result.clipboard)

    def hand_off(self, command: str, reason: str) -> None:
        term = self._config.terminal
        try:
            launch_in_terminal(
                command,
                self.session.cwd,
                self.session.env,
                term.handoff_terminal,
                term.shell,
                hold=reason == "privileged",
            )
        except ExecutorError as e:
            self.output.append_line(str(e), OutputKind.STDERR)
            return
        self._time_step("handed off")
        self._note(f"opened in {term.handoff_terminal}")
        why = {
            "privileged": "it may ask for a password (terminal.privileged_in_handoff)",
            PRIVILEGED_SHELL: "it is an interactive root shell",
        }.get(reason, "it is full-screen/interactive")
        where = display_path(self.session.cwd, Path.home())
        self.output.append_line(
            f"opened in {term.handoff_terminal} ({where}) — {why}", OutputKind.SYSTEM
        )

    def start_command(self, command: str) -> None:
        columns, rows = self.output.columns_rows()
        runner = CommandRunner(
            command,
            self.session.cwd,
            self.session.env,
            shell=self._config.terminal.shell,
            stop_grace_s=self._config.terminal.stop_grace_s,
            columns=columns,
            rows=rows,
        )

        summarizer, cwd, turn = OutputSummarizer(), self.session.cwd, self.turns.current

        def job(ctx: JobContext) -> ResultSummary:
            def on_output(text: str, stream: Stream) -> None:
                summarizer.feed(text)
                ctx.emit(text, OutputKind.STDERR if stream is Stream.STDERR else OutputKind.STDOUT)

            result = runner.run(on_output, ctx.set_secret)
            ctx.emit(result.footer(), OutputKind.SYSTEM)
            return summarizer.summary(result.returncode, cwd)  # stats listed names: off the GUI

        worker = Worker(job, name=command, on_cancel=runner.stop)
        worker.signals.output.connect(self._on_job_output)
        worker.signals.secret.connect(self._on_secret)
        worker.signals.finished.connect(lambda summary: self._on_command_summary(turn, summary))
        worker.signals.failed.connect(self._on_job_failed)
        worker.signals.done.connect(lambda: self._on_job_done(worker))
        if not self.output.at_line_start():
            self.output.append("\n")  # output starts below the echoed prompt line
        self._output_tail.reset()
        self._job = worker
        self._job_command = command
        self._runner = runner
        self.set_run_state(RunState.RUNNING)
        self.pool.start(worker)
        self._time_step("job started")

    def _on_job_output(self, text: str, kind: str) -> None:
        self._time_step("first output")
        if kind == OutputKind.SYSTEM:  # the footer
            self.output.end_stream()
            self.output.append_line(text, OutputKind.SYSTEM)
        else:
            self.output.feed(text, OutputKind(kind))
            self._output_tail.feed(text)

    def _on_secret(self, reading: bool) -> None:
        self.input.set_secret(reading and self._runner is not None)
        self.input.setFocus()

    def _on_job_failed(self, message: str) -> None:
        self.output.end_stream()
        self.output.append_line(message, OutputKind.STDERR)

    def _on_job_done(self, worker: Worker) -> None:
        if worker is not self._job:
            return  # a Jev lookup abandoned by Stop finishing late: nothing to reset
        self.output.end_stream()
        self._job = None
        self._job_command = ""
        self._runner = None
        self.set_run_state(RunState.IDLE)  # also unmasks the input
        self._finish_timing()

    def _on_stop(self) -> None:
        if self._job is None:
            return
        if self.run_state in (RunState.ROUTING, RunState.THINKING):
            # An HTTP call can't be interrupted; drop its answer and free the prompt now.
            # (A streaming answer also sees the cancel and closes its connection.)
            self._job.cancel()  # its finished signal is then never emitted
            self._job = None
            self._job_command = ""
            self.output.end_stream()
            self.set_run_state(RunState.IDLE)
            self.output.append_line("cancelled — AI lookup abandoned", OutputKind.SYSTEM)
            self._time_step("stopped")
            self._finish_timing()
        elif self.run_state is RunState.RUNNING:
            self.set_run_state(RunState.STOPPING)
            self._job.cancel()

    def copy_selection(self) -> None:
        if self.output.textCursor().hasSelection():
            self.output.copy()
        elif self.input.hasSelectedText():
            self.input.copy()

    def open_settings(self) -> None:
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(self._config, self)
            self.settings_dialog.saved.connect(self.apply_config)
        else:
            self.settings_dialog.load(self._config)
        self.settings_dialog.open()

    def apply_config(self, cfg: AppConfig) -> None:
        """Use saved settings now. AI clients are rebuilt; a job already running keeps the old
        ones (closed at exit). Font, theme and scrollback still need a restart."""
        self._config = cfg
        self._retired += [self.jev, self.generator]
        self.jev = JevClient(cfg)
        self.generator = Generator(cfg)
        self._output_tail.limit = cfg.privacy.output_chars
        self.panel.set_limit(cfg.history.panel_commands)
        if not cfg.privacy.output_chars:
            self._output_tail.reset()
        self.set_ai_status(self._initial_ai_status())
        self._init_generator_status()
        self._update_timer()
        self.check_ollama()
        where = display_path(app_paths().config_file, Path.home())
        self.output.append_line(f"settings saved to {where}", OutputKind.SYSTEM)

    # --- completion ------------------------------------------------------------------------

    def complete_input(self) -> None:
        """Tab: complete the word at the cursor (paths, executables) on the worker pool."""
        text, cursor = self.input.text(), self.input.cursorPosition()
        if not text.strip():
            return
        cwd, env = self.session.cwd, dict(self.session.env)
        worker = Worker(lambda ctx: completion.complete(text, cursor, cwd, env), name="complete")
        worker.signals.finished.connect(lambda result: self._on_completion(result, text, cursor))
        self.pool.start(worker)

    def _on_completion(self, result: completion.Completion | None, text: str, cursor: int) -> None:
        if result is None or self.input.text() != text or self.input.cursorPosition() != cursor:
            return  # nothing to add, or the input changed meanwhile
        if result.matches:
            shown = list(result.matches[:MAX_COMPLETIONS_SHOWN])
            more = len(result.matches) - len(shown)
            line = "  ".join(shown) + (f"  … and {more} more" if more else "")
            self.output.append_line(line, OutputKind.SYSTEM)
            return
        self.input.setText(result.line)
        self.input.setCursorPosition(result.cursor)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        # Enough for the full SIGINT → SIGTERM → SIGKILL escalation.
        wait_ms = int((2 * self._config.terminal.stop_grace_s + 1) * 1000)
        if not self.pool.shutdown(wait_ms):
            log.warning("background jobs still running at close")
        finished = self.turns.finish()
        if finished is not None:
            self.turns.persist(finished)  # the pool is gone: one small write on the way out
        self._status_timer.stop()
        for client in [self.jev, self.generator, *self._retired]:
            client.close()
        super().closeEvent(event)

    # --- --profile timings -------------------------------------------------------------------

    def _time_step(self, name: str) -> None:
        if self._timing is not None:
            self._timing.step(name)

    def _finish_timing(self) -> None:
        """Log the line's timings once nothing is left running or waiting on a dialog."""
        if self._timing is None or self._job is not None or self.confirm_dialog is not None:
            return
        turn = self.turns.current
        self._timing.finish(f"{turn.route}/{turn.source}" if turn is not None else "?")
        self._timing = None

    # --- history ---------------------------------------------------------------------------

    def _begin_turn(self, text: str) -> None:
        """A new turn for `text`; the previous one is finished and saved off the GUI thread."""
        finished = self.turns.finish()
        if finished is not None:
            self.pool.start(Worker(lambda ctx: self.turns.persist(finished), name="history"))
        self.turns.begin(text, self.session.cwd)

    def _previous_turns(self) -> list[Turn]:
        return self.turns.recent(self._config.history.context_turns)

    def _note_route(self, route: str, source: str) -> None:
        if (turn := self.turns.current) is not None:
            turn.route, turn.source = route, source

    def _note_command(self, command: str) -> None:
        turn = self.turns.current
        if turn is not None and command.strip() != turn.input:
            turn.command = clip(redact_text(command.strip()), 2000)

    def _note(self, note: str) -> None:
        if (turn := self.turns.current) is not None:
            turn.result.note = note

    def _note_opened(self, what: str) -> None:
        if (turn := self.turns.current) is not None and what not in turn.result.opened:
            turn.result.opened.append(what)

    def _on_command_summary(self, turn: Turn | None, summary: ResultSummary) -> None:
        if turn is None or not isinstance(summary, ResultSummary):
            return
        summary.opened, summary.note = turn.result.opened, turn.result.note
        turn.result = summary

    def reload_shell_history(self) -> None:
        """(Re)read the shell's history file on the pool: at start and when the file changes."""
        hf, writer = self.shell_history, self._history_writer
        limit = self._config.history.max_commands
        if hf is None:
            self._on_shell_history([])
            return
        serial = self._history_serial
        worker = Worker(lambda ctx: (serial, writer.read(hf, limit)), name="shell-history")
        # A bound method, not a lambda: Qt drops the result if the window is already gone.
        worker.signals.finished.connect(self._on_shell_history_read)
        self.pool.start(worker)

    def _on_shell_history_read(self, result: tuple[int, list[str]]) -> None:
        serial, entries = result
        if serial != self._history_serial:
            # A command ran after this read started and may be missing from it: read again.
            self._history_reload.start()
            return
        self._on_shell_history(entries)

    def _on_shell_history(self, entries: list[str]) -> None:
        entries = [*entries, *self._run_unsaved]  # run here, not written: kept this session
        self._shell_entries = entries
        self.panel.set_history(entries)
        saved = {shell_history.history_line(x) for x in entries}
        extra = [x for x in self._session_lines if shell_history.history_line(x) not in saved]
        self.input.set_history(entries + extra)
        self._watch_history_file()

    def _watch_history_file(self) -> None:
        """Watch the file, or its folder until it exists. Re-added each time: a shell that
        rewrites the file (zsh trimming to SAVEHIST) replaces it and drops the watch."""
        watch = self._history_watch
        if watch.files() or watch.directories():
            watch.removePaths(watch.files() + watch.directories())
        if self.shell_history is None:
            return
        path = self.shell_history.path
        target = path if path.exists() else path.parent
        if target.exists():
            watch.addPath(str(target))

    def _on_recall_added(self, command: str) -> None:
        self._session_lines.append(command)
        del self._session_lines[: -max(self._config.history.max_commands, 1)]

    def _record_command(self, command: str) -> None:
        """A command ran: list it now, and append it to the shell's history file (pool)."""
        if self._unrecorded or not shell_history.should_save(command):
            return  # ` cmd`: kept out of history, like HIST_IGNORE_SPACE
        line, keep = shell_history.history_line(command), max(self._config.history.max_commands, 1)
        self._history_serial += 1
        self._shell_entries.append(line)
        del self._shell_entries[:-keep]
        self.panel.set_history(self._shell_entries)
        hf, writer = self.shell_history, self._history_writer
        if hf is None or not hf.writable or not self._config.history.save_commands:
            self._run_unsaved.append(line)
            del self._run_unsaved[:-keep]
            return
        writer.queue(hf, command)  # in run order; the job may run beside an earlier one
        self.pool.start(Worker(lambda ctx: writer.flush(), name="history"))

    # --- side panel ------------------------------------------------------------------------

    def toggle_panel(self) -> None:
        """Ctrl+B / Panel button: show or hide History + Favourites; remembered in config."""
        show = self.panel.isHidden()
        self.panel.setVisible(show)
        self.panel_button.setChecked(show)
        if not show:
            self.input.setFocus()

        def save(ctx: JobContext) -> None:
            try:
                save_user_settings({"ui.side_panel": show})
            except ConfigError as e:
                log.warning("could not save the panel setting: %s", e)

        self.pool.start(Worker(save, name="settings"))

    def focus_input(self) -> None:
        """Ctrl+1 / Esc in the panel: back to the command box."""
        self.input.setFocus()

    def focus_panel(self, tab: int) -> None:
        """Ctrl+2 (History) / Ctrl+3 (Favourites): shown if hidden, its list focused."""
        if self.panel.isHidden():
            self.toggle_panel()
        self.panel.focus_tab(tab)

    def focus_output(self) -> None:
        """Ctrl+4: the output area, with a caret to select and copy from."""
        self.output.setFocus()

    def cycle_focus(self, step: int = 1) -> None:
        """F6 / Shift+F6: command box → output → panel's current tab (if shown) → back."""
        stops = ["input", "output"] + ([] if self.panel.isHidden() else ["panel"])
        focus = QApplication.focusWidget()
        if focus is not None and self.panel.isAncestorOf(focus):
            here = "panel"
        elif focus is self.output:
            here = "output"
        else:
            here = "input"
        target = stops[(stops.index(here) + step) % len(stops)] if here in stops else "input"
        if target == "panel":
            self.panel.focus_tab(self.panel.tabs.currentIndex())
        elif target == "output":
            self.focus_output()
        else:
            self.focus_input()

    def insert_command(self, command: str) -> None:
        """A panel row clicked: the command goes into the input, to edit or run."""
        if self.input.stdin_mode:
            self.output.append_line(
                f"`{self._job_command}` is running — not inserted (it would be typed into it)",
                OutputKind.WARNING,
            )
            return
        self.input.setText(command)
        self.input.setFocus()

    def run_from_panel(self, command: str) -> None:
        """A panel row double-clicked (or About / F1): submitted exactly like typed input.

        Busy: the command is only inserted (never while a command takes input).
        """
        if self.input.stdin_mode or self._job is not None:
            self.insert_command(command)
            if not self.input.stdin_mode:
                self.output.append_line(
                    f"busy: `{self._job_command}` is still running — press Enter when it ends",
                    OutputKind.WARNING,
                )
            return
        self.input.setText(command)
        self.input.submit()
        self.input.setFocus()

    def _save_favourites(self) -> None:
        version, items = self.favourites.snapshot()
        store = self.favourites
        self.pool.start(Worker(lambda ctx: store.save(version, items), name="favourites"))

    # --- look ------------------------------------------------------------------------------

    def _apply_theme(self, theme: str) -> None:
        c = THEMES[theme]
        self.setStyleSheet(
            f"""
            QMainWindow, QWidget {{ background: {c["background"]}; color: {c["foreground"]}; }}
            QPlainTextEdit {{ border: 1px solid {c["border"]}; }}
            QLineEdit {{
                background: {c["input_background"]}; border: 1px solid {c["border"]};
                padding: 3px;
            }}
            QLabel#prompt {{ color: {c[OutputKind.PROMPT]}; }}
            QPushButton {{
                background: {c["input_background"]}; border: 1px solid {c["border"]};
                padding: 3px 12px;
            }}
            QPushButton:disabled {{ color: {c[OutputKind.SYSTEM]}; }}
            QStatusBar QLabel {{ padding: 0 8px; }}
            QListWidget, QTabWidget::pane {{ border: 1px solid {c["border"]}; }}
            QListWidget::item:selected {{ background: {c["input_background"]}; }}
            QTabBar::tab {{
                background: {c["background"]}; border: 1px solid {c["border"]};
                padding: 3px 10px;
            }}
            QTabBar::tab:selected {{ background: {c["input_background"]}; }}
            QPushButton:checked {{ border-color: {c[OutputKind.PROMPT]}; }}
            QDockWidget QPushButton {{ padding: 3px 6px; }}
            QLabel#error {{ color: {c[OutputKind.WARNING]}; }}
            QLabel#note {{ color: {c[OutputKind.SYSTEM]}; }}
            QLineEdit:focus, QListWidget:focus, QPushButton:focus, QTabBar::tab:focus {{
                border: 1px solid {c[OutputKind.PROMPT]};
            }}
            """
        )
