"""Main window: output view, prompt + command input, Run/Stop, status bar.

Stage 2: commands are echoed, not executed. `:demo` runs a fake streaming job on the
worker pool to show the GUI stays responsive (removed when real execution arrives).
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

from somaari_ai import __version__
from somaari_ai.config import AppConfig, get_config
from somaari_ai.gui.settings_dialog import SettingsDialog
from somaari_ai.gui.terminal_view import (
    THEMES,
    CommandInput,
    OutputKind,
    TerminalView,
    current_host,
    current_user,
    format_prompt,
    resolve_font,
)
from somaari_ai.gui.worker import Worker, WorkerPool, demo_job

log = logging.getLogger(__name__)

DEMO_COMMAND = ":demo"


class RunState(StrEnum):
    IDLE = "Idle"
    RUNNING = "Running"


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
        self._cwd = Path.cwd()
        self._job: Worker | None = None
        self.demo_duration_s = 3.0
        self.pool = WorkerPool(parent=self)
        self.settings_dialog: SettingsDialog | None = None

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
        self.set_cwd(self._cwd)
        self.set_run_state(RunState.IDLE)
        self.set_ai_status(False)
        self.output.append_line(
            f"somaari-ai {__version__} — commands are echoed, not executed yet. "
            f"Type {DEMO_COMMAND} for a fake 3-second job.",
            OutputKind.SYSTEM,
        )
        self.input.setFocus()

    # --- state -----------------------------------------------------------------------------

    @property
    def run_state(self) -> RunState:
        return RunState.RUNNING if self._job is not None else RunState.IDLE

    def set_run_state(self, state: RunState) -> None:
        self.status_label.setText(state.value)
        self.stop_button.setEnabled(state is RunState.RUNNING)

    def set_ai_status(self, jev_ok: bool) -> None:
        self.ai_label.setText("AI: Jev ok" if jev_ok else "AI: Jev offline")

    def set_cwd(self, cwd: Path) -> None:
        self._cwd = cwd
        self.prompt_label.setText(format_prompt(self._user, self._host, cwd, Path.home()))

    # --- actions ---------------------------------------------------------------------------

    def _on_submit(self, command: str) -> None:
        self.output.append_line(f"{self.prompt_label.text()} {command}", OutputKind.PROMPT)
        self.command_submitted.emit(command)
        stripped = command.strip()
        if stripped == DEMO_COMMAND:
            self.start_demo_job()
        elif stripped:
            self.output.append_line(command, OutputKind.STDOUT)

    def start_demo_job(self) -> None:
        if self._job is not None:
            self.output.append_line("a job is already running", OutputKind.STDERR)
            return
        duration = self.demo_duration_s
        worker = Worker(lambda ctx: demo_job(ctx, duration_s=duration), name="demo")
        worker.signals.output.connect(
            lambda text, kind: self.output.append_line(text, OutputKind(kind))
        )
        worker.signals.failed.connect(lambda msg: self.output.append_line(msg, OutputKind.STDERR))
        worker.signals.done.connect(self._on_job_done)
        self._job = worker
        self.set_run_state(RunState.RUNNING)
        self.pool.start(worker)

    def _on_job_done(self) -> None:
        self._job = None
        self.set_run_state(RunState.IDLE)

    def _on_stop(self) -> None:
        if self._job is not None:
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
        grace_ms = int(self._config.terminal.stop_grace_s * 1000)
        if not self.pool.shutdown(grace_ms):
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
