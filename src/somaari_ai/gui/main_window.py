"""Main window: output view, prompt + command input, Run/Stop, status bar.

Input goes: builtins (cd, export, …) → detector (URL, path, search, app, shell). Every shell
command then goes through security.validate(): allow runs, confirm asks first (ConfirmDialog),
block never runs. Approved commands go to the terminal handoff (full-screen programs, sudo) or
the PTY executor on the worker pool; the rest open detached via openers. One foreground command
at a time.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from somaari_ai import __version__, openers, security
from somaari_ai.builtins import Action, run_builtin
from somaari_ai.config import AppConfig, get_config
from somaari_ai.detector import DetectContext, detect
from somaari_ai.executor import (
    CommandRunner,
    ExecutorError,
    Stream,
    handoff_reason,
    launch_in_terminal,
)
from somaari_ai.gui.confirm_dialog import ConfirmDialog
from somaari_ai.gui.settings_dialog import SettingsDialog
from somaari_ai.gui.terminal_view import (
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
from somaari_ai.gui.worker import JobContext, Worker, WorkerPool
from somaari_ai.models import Intent, RouteDecision
from somaari_ai.session import Session

log = logging.getLogger(__name__)


class RunState(StrEnum):
    IDLE = "Idle"
    RUNNING = "Running"
    STOPPING = "Stopping…"


class MainWindow(QMainWindow):
    command_submitted = Signal(str)
    stop_requested = Signal()

    def __init__(self, config: AppConfig | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._config = config or get_config()
        ui = self._config.ui
        self.setWindowTitle("somaari-ai")
        self.resize(900, 560)

        self._user = current_user()
        self._host = current_host()
        self.session = Session.create()
        self._job: Worker | None = None
        self._job_command = ""
        self.pool = WorkerPool(parent=self)
        self.apps = openers.AppRegistry.from_config(self._config.applications)
        # Read the .desktop files off the GUI thread so the first `open X` stays fast.
        self.pool.start(Worker(lambda ctx: self.apps.warm(), name="app-index"))
        # Load the bash parser off the GUI thread too; the first command then validates fast.
        self.pool.start(Worker(lambda ctx: security.warm(), name="parser"))
        self.settings_dialog: SettingsDialog | None = None
        self.confirm_dialog: ConfirmDialog | None = None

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
        self.run_button = QPushButton("Run")
        self.stop_button = QPushButton("Stop")
        self.settings_button = QPushButton("Settings")
        self.status_label = QLabel()
        self.ai_label = QLabel()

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
        bar.addPermanentWidget(self.settings_button)

        self.input.submitted.connect(self._on_submit)
        self.input.stop_requested.connect(self.stop_requested)
        self.input.clear_requested.connect(self.output.clear)
        self.input.copy_requested.connect(self.copy_selection)
        self.output.copy_requested.connect(self.copy_selection)
        self.input.eof_requested.connect(self.close)
        self.run_button.clicked.connect(lambda: self.input.submit())
        self.stop_button.clicked.connect(lambda: self.stop_requested.emit())
        self.stop_requested.connect(self._on_stop)
        self.settings_button.clicked.connect(self.open_settings)

        self._apply_theme(ui.theme)
        self.set_cwd(self.session.cwd)
        self.set_run_state(RunState.IDLE)
        self.set_ai_status(False)
        self.output.append_line(
            f"somaari-ai {__version__} — type a shell command, or `help`.", OutputKind.SYSTEM
        )
        self.input.setFocus()

    # --- state -----------------------------------------------------------------------------

    @property
    def run_state(self) -> RunState:
        return RunState(self.status_label.text())

    def set_run_state(self, state: RunState) -> None:
        self.status_label.setText(state.value)
        self.stop_button.setEnabled(state is RunState.RUNNING)

    def set_ai_status(self, jev_ok: bool) -> None:
        self.ai_label.setText("AI: Jev ok" if jev_ok else "AI: Jev offline")

    @property
    def cwd(self) -> Path:
        return self.session.cwd

    def set_cwd(self, cwd: Path) -> None:
        self.prompt_label.setText(format_prompt(self._user, self._host, cwd, Path.home()))

    # --- actions ---------------------------------------------------------------------------

    def _on_submit(self, command: str) -> None:
        self.output.append_line(f"{self.prompt_label.text()} {command}", OutputKind.PROMPT)
        self.command_submitted.emit(command)
        if not command.strip():
            return
        if self._job is not None:
            self.output.append_line(
                f"busy: `{self._job_command}` is still running — press Stop or Ctrl+C first",
                OutputKind.SYSTEM,
            )
            self.input.setText(command)  # refuse, but keep what they typed
            return
        if self._run_builtin(command):
            return
        ctx = DetectContext.create(self.session.cwd, self.session.env, self._config, self.apps)
        decision = detect(command, ctx)
        if decision is None or decision.intent in (Intent.ASK_AI, Intent.HELP):
            self._not_sure(command.strip())
        elif decision.intent is Intent.SHELL:
            self.run_shell(decision.command or command)
        elif decision.intent is Intent.UNKNOWN:
            self.output.append_line(decision.reason, OutputKind.STDERR)
        else:
            try:
                self._open(decision)
            except openers.OpenerError as e:
                self.output.append_line(str(e), OutputKind.STDERR)

    def run_shell(self, command: str, origin: security.Origin = "user") -> None:
        """The one way into the shell: policy check, then confirmation if needed, then run."""
        ctx = security.SecurityContext.create(
            self.session.cwd, self.session.env, self._config.security
        )
        result = security.validate(command, origin, ctx)
        if result.verdict is security.Verdict.ALLOW:
            self._dispatch(result)
            return
        if result.verdict is security.Verdict.BLOCK:
            self.output.append_line(f"blocked: {result.reasons[0]}", OutputKind.STDERR)
        dialog = ConfirmDialog(result, self, self.output.font())
        dialog.finished.connect(lambda code: self._on_confirm_finished(dialog, code))
        self.confirm_dialog = dialog
        dialog.open()

    def _on_confirm_finished(self, dialog: ConfirmDialog, code: int) -> None:
        self.confirm_dialog = None
        dialog.deleteLater()
        result = dialog.result
        if result.verdict is security.Verdict.CONFIRM:
            if code == ConfirmDialog.DialogCode.Accepted:
                self._dispatch(result)
            else:
                self.output.append_line("cancelled — nothing was run", OutputKind.SYSTEM)
                self.input.setText(result.command)  # keep it so it can be edited
        self.input.setFocus()

    def _dispatch(self, result: security.ValidationResult) -> None:
        """Run a command the policy allowed or the user approved."""
        command = result.command
        # Privileged commands (sudo…, however deeply nested) need a real terminal for the password.
        reason = (
            "sudo"
            if result.privileged
            else handoff_reason(
                command,
                self._config.terminal.handoff_programs,
                self._config.terminal.handoff_programs_no_args,
            )
        )
        if reason:
            self.hand_off(command, reason)
        else:
            self.start_command(command)

    def _not_sure(self, text: str) -> None:
        if len(text.split()) == 1:
            message = f"`{text}` isn't an installed command, file or URL"
        else:
            message = "Not sure what you mean"
        self.output.append_line(
            f"{message} — AI routing arrives in a later stage.", OutputKind.SYSTEM
        )

    def _open(self, decision: RouteDecision) -> None:
        cfg, cwd, env = self._config, self.session.cwd, self.session.env
        if decision.intent is Intent.URL and decision.target:
            openers.open_url(decision.target, cfg.browser, cwd, env)
            note = f"opening {decision.target}"
        elif decision.intent in (Intent.FILE, Intent.DIRECTORY) and decision.target:
            path = Path(decision.target)
            openers.open_path(path, cwd, env)
            note = f"opening {display_path(path, Path.home())}"
        elif decision.intent is Intent.APPLICATION and decision.application:
            app = self.apps.find(decision.application)
            if app is None:
                raise openers.OpenerError(f"{decision.application} is not installed")
            openers.launch_app(app, cwd, env)
            note = f"launching {app.name}"
        elif decision.intent is Intent.WEB_SEARCH and decision.search_query:
            openers.web_search(decision.search_query, cfg.search, cfg.browser, cwd, env)
            note = f"searching {cfg.search.engine}: {decision.search_query}"
        else:
            raise openers.OpenerError(f"can't open {decision.intent.value} yet")
        self.output.append_line(note, OutputKind.SYSTEM)

    def _run_builtin(self, command: str) -> bool:
        result = run_builtin(command, self.session, self.input.history)
        if result is None:
            return False
        for text, kind in result.lines:
            self.output.append_line(text, OutputKind(kind))
        if result.cwd_changed:
            self.set_cwd(self.session.cwd)
        if result.action is Action.CLEAR:
            self.output.clear()
        elif result.action is Action.EXIT:
            self.close()
        return True

    def hand_off(self, command: str, reason: str) -> None:
        term = self._config.terminal
        try:
            launch_in_terminal(
                command,
                self.session.cwd,
                self.session.env,
                term.handoff_terminal,
                term.shell,
                hold=reason == "sudo",
            )
        except ExecutorError as e:
            self.output.append_line(str(e), OutputKind.STDERR)
            return
        why = "it may ask for a password" if reason == "sudo" else "it is full-screen/interactive"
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

        def job(ctx: JobContext) -> None:
            result = runner.run(
                lambda text, stream: ctx.emit(
                    text, OutputKind.STDERR if stream is Stream.STDERR else OutputKind.STDOUT
                )
            )
            ctx.emit(result.footer(), OutputKind.SYSTEM)

        worker = Worker(job, name=command, on_cancel=runner.stop)
        worker.signals.output.connect(self._on_job_output)
        worker.signals.failed.connect(self._on_job_failed)
        worker.signals.done.connect(self._on_job_done)
        if not self.output.at_line_start():
            self.output.append("\n")  # output starts below the echoed prompt line
        self._job = worker
        self._job_command = command
        self.set_run_state(RunState.RUNNING)
        self.pool.start(worker)

    def _on_job_output(self, text: str, kind: str) -> None:
        if kind == OutputKind.SYSTEM:  # the footer
            self.output.end_stream()
            self.output.append_line(text, OutputKind.SYSTEM)
        else:
            self.output.feed(text, OutputKind(kind))

    def _on_job_failed(self, message: str) -> None:
        self.output.end_stream()
        self.output.append_line(message, OutputKind.STDERR)

    def _on_job_done(self) -> None:
        self.output.end_stream()
        self._job = None
        self._job_command = ""
        self.set_run_state(RunState.IDLE)

    def _on_stop(self) -> None:
        if self._job is not None and self.run_state is RunState.RUNNING:
            self.set_run_state(RunState.STOPPING)
            self._job.cancel()

    def copy_selection(self) -> None:
        if self.output.textCursor().hasSelection():
            self.output.copy()
        elif self.input.hasSelectedText():
            self.input.copy()

    def open_settings(self) -> None:
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(self)
        self.settings_dialog.open()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        # Enough for the full SIGINT → SIGTERM → SIGKILL escalation.
        wait_ms = int((2 * self._config.terminal.stop_grace_s + 1) * 1000)
        if not self.pool.shutdown(wait_ms):
            log.warning("background jobs still running at close")
        super().closeEvent(event)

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
            """
        )
