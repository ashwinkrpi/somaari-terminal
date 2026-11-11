"""Main window: output view, prompt + command input, Run/Stop, status bar.

The window is the GUI front end of controller.py (controller.FrontEnd): the flow described
here lives in the controller, which this window feeds with input and shows the results of.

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
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, Qt, QTimer, Signal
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

from somaari_terminal import __version__, completion, openers, security
from somaari_terminal.config import AppConfig, ConfigError, app_paths, save_user_settings
from somaari_terminal.controller import (  # noqa: F401 (states re-exported for callers)
    ACTION_SCHEME,
    CHOOSE_SCHEME,
    EDIT_SCHEME,
    AiStatus,
    Controller,
    GenStatus,
    Job,
    Opened,
    RunState,
    open_on_desktop,
)
from somaari_terminal.executor import PRIVILEGED_SHELL, ExecutorError, launch_in_terminal
from somaari_terminal.favourites import Favourites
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
from somaari_terminal.history import TurnHistory
from somaari_terminal.models import AiRoute, RouteDecision
from somaari_terminal.session import Session

log = logging.getLogger(__name__)

STATUS_CHECK_MS = 60_000  # the Ollama probe timer (only when enabled and the window is shown)
MAX_COMPLETIONS_SHOWN = 100
HISTORY_RELOAD_MS = 300  # coalesce a burst of shell-history file changes into one re-read
PANEL_WIDTH = 280  # the History/Favourites panel's starting width (px; the user can drag it)


class _Relay(QObject):
    """Delivers one worker's signals to plain callables on the GUI thread.

    A child of the window, so Qt drops anything still queued once the window is gone.
    """

    def __init__(
        self, parent, output=None, secret=None, finished=None, failed=None, done=None
    ) -> None:
        super().__init__(parent)
        self._output, self._secret = output, secret
        self._finished, self._failed, self._done = finished, failed, done

    def connect(self, worker: Worker) -> None:
        signals = worker.signals
        if self._output is not None:
            signals.output.connect(self.on_output)
        if self._secret is not None:
            signals.secret.connect(self.on_secret)
        if self._finished is not None:
            signals.finished.connect(self.on_finished)
        if self._failed is not None:
            signals.failed.connect(self.on_failed)
        signals.done.connect(self.on_done)

    def on_output(self, text: str, kind: str) -> None:
        self._output(text, kind)

    def on_secret(self, reading: bool) -> None:
        self._secret(reading)

    def on_finished(self, result: object) -> None:
        self._finished(result)

    def on_failed(self, message: str) -> None:
        self._failed(message)

    def on_done(self) -> None:
        if self._done is not None:
            self._done()
        self._output = self._secret = self._finished = self._failed = self._done = None
        self.deleteLater()


class MainWindow(QMainWindow):
    command_submitted = Signal(str)
    stop_requested = Signal()

    def __init__(self, config: AppConfig | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        # What happens to each line lives in the controller; this window is its front end.
        self.ctl = Controller(self, config)
        ui, hist = self._config.ui, self._config.history
        self.setWindowTitle("somaari-terminal")
        self.resize(900, 560)
        # Before any child exists: sizes (e.g. the side panel's button row) use the theme.
        self._apply_theme(ui.theme)

        self._user = current_user()
        self._host = current_host()
        self.pool = WorkerPool(parent=self)
        # Read the .desktop files off the GUI thread so the first `open X` stays fast.
        self.pool.start(Worker(lambda ctx: self.apps.warm(), name="app-index"))
        # Load the bash parser off the GUI thread too; the first command then validates fast.
        self.pool.start(Worker(lambda ctx: security.warm(), name="parser"))
        self.settings_dialog: SettingsDialog | None = None
        self.confirm_dialog: ConfirmDialog | None = None
        self.file_dialog: QFileDialog | None = None
        self._history_watch = QFileSystemWatcher(self)  # inotify: no polling
        self._history_reload = QTimer(self)
        self._history_reload.setSingleShot(True)
        self._history_reload.setInterval(HISTORY_RELOAD_MS)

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
        self.input.clear_requested.connect(self.ctl.expire_chooser)
        self.input.copy_requested.connect(self.copy_selection)
        self.output.copy_requested.connect(self.copy_selection)
        self.output.leave_requested.connect(self.focus_input)
        self.output.link_activated.connect(self._on_link)
        self.input.eof_requested.connect(self.ctl.eof)
        self.input.edit_requested.connect(self.edit_proposal)
        self.input.choice_selected.connect(self.choose_number)
        self.input.tab_pressed.connect(self.complete_input)
        self.input.max_history = hist.max_commands
        self.input.history_added.connect(self.ctl.note_recall)
        self._history_watch.fileChanged.connect(self._history_reload.start)
        self._history_watch.directoryChanged.connect(self._history_reload.start)
        self._history_reload.timeout.connect(self.reload_shell_history)
        self.panel.insert_requested.connect(self.insert_command)
        self.panel.run_requested.connect(self.run_from_panel)
        self.panel.copy_requested.connect(lambda text: QGuiApplication.clipboard().setText(text))
        self.panel.changed.connect(self.ctl.save_favourites)
        self.panel.leave_requested.connect(self.focus_input)
        self.panel_button.clicked.connect(lambda: self.toggle_panel())
        self.run_button.clicked.connect(lambda: self.input.submit())
        self.stop_button.clicked.connect(lambda: self.stop_requested.emit())
        self.stop_requested.connect(self.ctl.stop)
        self.settings_button.clicked.connect(self.open_settings)
        self.about_button.clicked.connect(lambda: self.run_from_panel("about"))

        self.ctl.start()  # first state, and the shell history read on the pool
        self.output.append_line(
            f"somaari-terminal {__version__} — type a shell command, `help` (F1) or `about`.",
            OutputKind.SYSTEM,
        )
        self.input.setFocus()

    # --- controller state, under the names the window has always had ----------------------

    @property
    def _config(self) -> AppConfig:
        return self.ctl.config

    @_config.setter
    def _config(self, cfg: AppConfig) -> None:
        self.ctl.config = cfg

    @property
    def session(self) -> Session:
        return self.ctl.session

    @property
    def apps(self) -> openers.AppRegistry:
        return self.ctl.apps

    @apps.setter
    def apps(self, apps: openers.AppRegistry) -> None:
        self.ctl.apps = apps

    @property
    def jev(self):
        return self.ctl.jev

    @jev.setter
    def jev(self, client) -> None:
        self.ctl.jev = client

    @property
    def generator(self):
        return self.ctl.generator

    @generator.setter
    def generator(self, generator) -> None:
        self.ctl.generator = generator

    @property
    def turns(self) -> TurnHistory:
        return self.ctl.turns

    @property
    def favourites(self) -> Favourites:
        return self.ctl.favourites

    @property
    def shell_history(self):
        return self.ctl.shell_history

    @property
    def _job(self) -> Job | None:
        return self.ctl.job

    @property
    def _job_command(self) -> str:
        return self.ctl.job_command

    @property
    def _retired(self) -> list:
        return self.ctl.retired

    @property
    def _output_tail(self):
        return self.ctl.output_tail

    @property
    def _chooser_serial(self) -> int:
        return self.ctl.chooser_serial

    @property
    def _proposal_serial(self) -> int:
        return self.ctl.proposal_serial

    @property
    def _ollama_checking(self) -> bool:
        return self.ctl.ollama_checking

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
        self.ctl.set_ai_status(status)

    @property
    def generator_status(self) -> str:
        return self.gen_label.text().removeprefix("Generator: ")

    def status_changed(self) -> None:
        self.ai_label.setText(f"AI: {self.ctl.ai_status.value}")
        self.gen_label.setText(f"Generator: {self.ctl.generator_status}")
        self.ollama_label.setText(self.ctl.ollama_text)

    def _init_generator_status(self) -> None:
        self.ctl._init_generator_status()

    def check_ollama(self) -> None:
        """Probe Ollama on the worker pool (on show, then ≤1/min). Nothing if it is off."""
        if not self.isVisible() or self.isMinimized():
            return
        self.ctl.check_ollama()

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

    cwd_changed = set_cwd

    # --- front end: output and input (controller.FrontEnd) ---------------------------------

    def show_line(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        self.output.append_line(text, kind)

    def show_link(self, text: str, href: str) -> None:
        self.output.append_link(text, href)

    def feed(self, text: str, kind: OutputKind) -> None:
        self.output.feed(text, kind)

    def end_stream(self) -> None:
        self.output.end_stream()

    def fresh_line(self) -> None:
        if not self.output.at_line_start():
            self.output.append("\n")

    def clear_output(self) -> None:
        self.output.clear()

    def columns_rows(self) -> tuple[int, int]:
        return self.output.columns_rows()

    def set_input(self, text: str) -> None:
        self.input.setText(text)

    def recall_history(self) -> list[str]:
        return self.input.history

    def set_history(self, entries: list[str], recall: list[str] | None) -> None:
        self.panel.set_history(entries)
        if recall is not None:  # the file was (re)read
            self.input.set_history(recall)
            self._watch_history_file()

    def set_choice_count(self, count: int) -> None:
        self.input.choice_count = count

    def set_secret(self, reading: bool) -> None:
        self.input.set_secret(reading)
        self.input.setFocus()

    def copy_text(self, text: str) -> None:
        QGuiApplication.clipboard().setText(text)

    # --- front end: work -------------------------------------------------------------------

    def start_job(self, job: Job) -> None:
        """Run a controller job on the worker pool; its callbacks arrive on the GUI thread."""
        worker = Worker(job.fn, name=job.name, on_cancel=job.on_cancel)
        relay = _Relay(
            self, job.on_output, job.on_secret, job.on_finished, job.on_failed, job.on_done
        )
        relay.connect(worker)
        job.handle = worker
        self.pool.start(worker)

    def run_background(self, fn, name: str, on_result=None, on_done=None) -> None:
        worker = Worker(lambda ctx: fn(), name=name)
        if on_result is not None or on_done is not None:
            _Relay(self, finished=on_result, done=on_done).connect(worker)
        self.pool.start(worker)

    def start_command(self, command: str) -> None:
        self.ctl.run_in_pty(command)

    def open_target(self, decision: RouteDecision) -> Opened:
        return open_on_desktop(
            decision, self._config, self.session.cwd, self.session.env, self.apps
        )

    def confirm(self, result: security.ValidationResult) -> None:
        dialog = ConfirmDialog(result, self, self.output.font())
        dialog.finished.connect(lambda code: self._on_confirm_finished(dialog, code))
        self.confirm_dialog = dialog
        dialog.open()

    def _on_confirm_finished(self, dialog: ConfirmDialog, code: int) -> None:
        self.confirm_dialog = None
        dialog.deleteLater()
        self.ctl.confirm_done(dialog.result, code == ConfirmDialog.DialogCode.Accepted)
        self.input.setFocus()

    def hand_off(self, command: str, reason: str) -> str | None:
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
            return None
        why = {
            "privileged": "it may ask for a password (terminal.privileged_in_handoff)",
            PRIVILEGED_SHELL: "it is an interactive root shell",
        }.get(reason, "it is full-screen/interactive")
        where = display_path(self.session.cwd, Path.home())
        self.output.append_line(
            f"opened in {term.handoff_terminal} ({where}) — {why}", OutputKind.SYSTEM
        )
        return f"opened in {term.handoff_terminal}"

    def pick_file(self) -> None:
        """ "Open file…": a file dialog in the current folder; the pick opens like `open <path>`."""
        dialog = QFileDialog(self, "Open file", str(self.session.cwd))
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.fileSelected.connect(self.ctl.open_file)
        dialog.finished.connect(lambda _code: self._on_file_dialog_closed(dialog))
        self.file_dialog = dialog
        dialog.open()

    def _on_file_dialog_closed(self, dialog: QFileDialog) -> None:
        if self.file_dialog is dialog:
            self.file_dialog = None
        dialog.deleteLater()
        self.input.setFocus()

    # --- actions ---------------------------------------------------------------------------

    def _on_submit(self, command: str) -> None:
        if self.ctl.feed_stdin(command):
            return
        stamp = f"[{datetime.now():%H:%M:%S}] " if self._config.ui.timestamps else ""
        self.output.append_line(f"{stamp}{self.prompt_label.text()} {command}", OutputKind.PROMPT)
        self.command_submitted.emit(command)
        self.ctl.submit(command)

    def choose_number(self, number: int) -> None:
        """Number key n on an empty input = clicking option n of the open chooser."""
        if self.ctl.choose_number(number):
            self.input.setFocus()

    def _on_link(self, href: str) -> None:
        if self.ctl.activate(href):
            self.input.setFocus()

    def edit_proposal(self) -> None:
        """Alt+E / the edit link: the last proposal goes into the input to change and send."""
        if self.ctl.edit_proposal():
            self.input.setFocus()

    def run_shell(
        self, command: str, origin: security.Origin = "user", ai_risk_hint: bool = False
    ) -> None:
        self.ctl.run_shell(command, origin, ai_risk_hint=ai_risk_hint)

    def generate_command(self, text: str, ai: AiRoute | None) -> None:
        self.ctl.generate_command(text, ai)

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
        self.ctl.apply_config(cfg)
        self.panel.set_limit(cfg.history.panel_commands)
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
        self._status_timer.stop()
        self.ctl.close()  # the pool is gone: the last turn is saved on the way out
        super().closeEvent(event)

    # --- shell history ---------------------------------------------------------------------

    def reload_shell_history(self) -> None:
        """(Re)read the shell's history file on the pool: at start and when the file changes."""
        self.ctl.reload_shell_history()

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
