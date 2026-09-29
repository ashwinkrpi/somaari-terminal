"""Main window: output view, prompt + command input, Run/Stop, status bar.

Input goes through router.py: builtins (cd, export, …) → detector (URL, path, search, app,
shell) on the GUI thread, then Jev on the worker pool for anything the detector can't place.
A confident shell_request goes to the generator (worker pool) for one proposed command, which
is shown and then treated like any other command with origin "ai"; ask_ai streams a text
answer and never runs anything. Every shell command goes through security.validate(): allow
runs, confirm asks first (ConfirmDialog), block never runs. Approved commands go to the
terminal handoff (full-screen programs, sudo) or the PTY executor on the worker pool; the rest
open detached via openers. One foreground job (command, Jev lookup or AI answer) at a time.

Each submitted line is a history.Turn: how it was routed and a short result summary. Jev, the
generator and `open …` target resolution see the recent turns via context.py (summaries only),
so "open the main one" after "show the python files" can work. Finished turns and command
recall are saved (redacted) on the worker pool.
"""

from __future__ import annotations

import logging
import threading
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

from somaari_ai import __version__, openers, router, security
from somaari_ai.ai.generator import (
    BAD_PROPOSAL_MESSAGE,
    Generator,
    GeneratorError,
    OutputTail,
    Proposal,
    answer_input,
)
from somaari_ai.ai.jev_client import JevClient, jev_available
from somaari_ai.builtins import Action, BuiltinResult, run_builtin
from somaari_ai.candidates import Candidate
from somaari_ai.config import AppConfig, app_paths, get_config
from somaari_ai.context import (
    build_generator_context,
    build_jev_state,
    recent_paths,
    recent_turns,
)
from somaari_ai.detector import DetectContext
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
from somaari_ai.history import (
    COMMANDS_FILE,
    CommandHistory,
    OutputSummarizer,
    ResultSummary,
    Turn,
    TurnHistory,
    clip,
)
from somaari_ai.models import AiRoute, Gate, Intent, RouteDecision
from somaari_ai.redact import redact_text
from somaari_ai.session import Session

log = logging.getLogger(__name__)

CHOOSE_SCHEME = "choose"  # chooser link hrefs: choose:<serial>:<candidate id>
ACTION_SCHEME = "act"  # no-generator chooser: act:<serial>:search|type|cancel
EDIT_SCHEME = "edit"  # edit:<serial> puts that AI proposal into the input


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
        self.jev = JevClient(self._config)
        self.generator = Generator(self._config)
        self._chooser: dict[str, Candidate] = {}  # the current target chooser, by candidate id
        self._chooser_serial = 0
        self._action_request = ""  # the request behind the current no-generator chooser
        self._proposal = ""  # the last AI-proposed command (Alt+E / edit link)
        self._proposal_serial = 0
        self._output_tail = OutputTail(self._config.privacy.output_chars)  # "summarise that"
        hist, history_dir = self._config.history, app_paths().history_dir
        self.turns = TurnHistory(hist.max_turns, history_dir if hist.persist else None)
        self.command_history = CommandHistory(
            history_dir / COMMANDS_FILE if hist.save_commands else None, hist.max_commands
        )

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
        self.input.clear_requested.connect(self._expire_chooser)
        self.input.copy_requested.connect(self.copy_selection)
        self.output.copy_requested.connect(self.copy_selection)
        self.output.link_activated.connect(self._on_link)
        self.input.eof_requested.connect(self.close)
        self.input.edit_requested.connect(self.edit_proposal)
        self.input.set_history(self.command_history.load())  # small file, read once
        self.input.history_added.connect(self._save_command)
        self.run_button.clicked.connect(lambda: self.input.submit())
        self.stop_button.clicked.connect(lambda: self.stop_requested.emit())
        self.stop_requested.connect(self._on_stop)
        self.settings_button.clicked.connect(self.open_settings)

        self._apply_theme(ui.theme)
        self.set_cwd(self.session.cwd)
        self.set_run_state(RunState.IDLE)
        self.set_ai_status(self._initial_ai_status())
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
        self._expire_chooser()  # a new request makes earlier choices stale
        if self._job is not None:
            self.output.append_line(
                f"busy: `{self._job_command}` is still running — press Stop or Ctrl+C first",
                OutputKind.SYSTEM,
            )
            self.input.setText(command)  # refuse, but keep what they typed
            return
        self._begin_turn(command)
        ctx = DetectContext.create(self.session.cwd, self.session.env, self._config, self.apps)
        outcome = router.route_local(command, self.session, self.input.history, ctx)
        if outcome is None:
            self.route_with_ai(command.strip())
        elif outcome.builtin is not None:
            self._note_route("builtin", "user")
            self._show_builtin(outcome.builtin)
        elif outcome.decision is not None:
            self._note_route(outcome.decision.intent.value, outcome.decision.source)
            self._carry_out(outcome.decision, command)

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
        """Ask Jev on the worker pool; the GUI stays responsive and Stop cancels the wait."""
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

        def job(ctx: JobContext) -> tuple[router.RouteOutcome, bool]:
            state = build_jev_state(text, cwd, env, cfg, apps, recent_turns(turns, cfg))
            gatherer = router.make_gatherer(cwd, env, cfg, apps, recent_paths(turns))
            generator_ok, _ = generator.available()  # config/keys; may probe local Ollama
            outcome = router.route_ai(text, state, client, cfg, gatherer, generator_ok)
            return outcome, generator_ok

        worker = Worker(job, name="jev")
        worker.signals.finished.connect(lambda result: self._on_ai_routed(*result, text=text))
        worker.signals.failed.connect(self._on_ai_failed)
        worker.signals.done.connect(lambda: self._on_job_done(worker))
        self._job = worker
        self._job_command = text
        self.set_run_state(RunState.ROUTING)
        self.pool.start(worker)

    def _on_ai_routed(
        self, outcome: router.RouteOutcome, generator_ok: bool = True, text: str = ""
    ) -> None:
        if outcome.kind is router.OutcomeKind.UNAVAILABLE:
            self._note_route("unavailable", "user")
            off = outcome.error_kind in ("disabled", "cloud off")
            self.set_ai_status(AiStatus.OFF if off else AiStatus.OFFLINE)
            if text and len(text.split()) == 1:
                self.output.append_line(
                    f"`{text}` isn't an installed command, file or URL", OutputKind.STDERR
                )
            self.output.append_line(outcome.message, OutputKind.SYSTEM)
            return
        if outcome.kind is router.OutcomeKind.ERROR or outcome.ai is None:
            self._note_route("error", "jev")
            self.set_ai_status(AiStatus.ERROR)
            self.output.append_line(
                outcome.message or router.BAD_DECISION_MESSAGE, OutputKind.STDERR
            )
            return
        self.set_ai_status(AiStatus.OK)
        ai = outcome.ai
        self._note_route(ai.jev_intent if ai.gate is Gate.ACT else "not sure", "jev")
        self.output.append_line(router.format_decision(ai), OutputKind.SYSTEM)
        if ai.gate is Gate.ACT:
            if outcome.no_generator:
                self._show_no_generator(text)
                return
            if ai.intent is Intent.SHELL:
                self.generate_command(text, ai)
                return
            if ai.intent is Intent.ASK_AI:
                self.answer(text)
                return
            if outcome.target is not None and outcome.decision is not None:
                self.output.append_line(router.format_target(outcome), OutputKind.SYSTEM)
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
        self.output.append_line(
            router.format_choices(ai, generator_ok=generator_ok), OutputKind.SYSTEM
        )

    # --- target chooser --------------------------------------------------------------------

    def _show_target_choices(self, choices: tuple[Candidate, ...]) -> None:
        """Clickable lines. Only ids in this chooser's own map can ever be opened from it."""
        self._chooser_serial += 1
        self._chooser = {c.id: c for c in choices}
        self.output.append_line(router.CHOOSE_TARGET_MESSAGE, OutputKind.SYSTEM)
        for i, candidate in enumerate(choices, 1):
            href = f"{CHOOSE_SCHEME}:{self._chooser_serial}:{candidate.id}"
            self.output.append_link(f"  {i}) {candidate.display}", href)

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
        if scheme == ACTION_SCHEME and current and self._action_request:
            self._run_action(key)
            return
        candidate = self._chooser.get(key) if current else None
        if scheme != CHOOSE_SCHEME or candidate is None:
            self.output.append_line(
                "that choice has expired — type the request again", OutputKind.SYSTEM
            )
            return
        self._carry_out(router.candidate_decision(candidate), "")
        self.input.setFocus()

    def _expire_chooser(self) -> None:
        self._chooser = {}
        self._action_request = ""

    def _show_no_generator(self, text: str) -> None:
        """ "No AI generator available." + web search / type it myself / cancel."""
        self.output.append_line(router.NO_GENERATOR_MESSAGE, OutputKind.SYSTEM)
        self._chooser_serial += 1
        self._chooser = {}
        self._action_request = text
        for i, (action, label) in enumerate(router.NO_GENERATOR_ACTIONS.items(), 1):
            self.output.append_link(
                f"  {i}) {label}", f"{ACTION_SCHEME}:{self._chooser_serial}:{action}"
            )

    def _run_action(self, action: str) -> None:
        text = self._action_request
        self._expire_chooser()
        if action == "search":
            query = router.web_query(text, self._config.search.prefixes)
            decision = RouteDecision(intent=Intent.WEB_SEARCH, source="user", search_query=query)
            self._carry_out(decision, text)
        elif action == "type":
            self.input.setText(text)
            self.output.append_line("type the command you want and press Enter", OutputKind.SYSTEM)
        else:
            self.output.append_line("cancelled — nothing was run", OutputKind.SYSTEM)
        self.input.setFocus()

    # --- generator -------------------------------------------------------------------------

    def _start_ai_job(self, worker: Worker, text: str) -> None:
        worker.signals.done.connect(lambda: self._on_job_done(worker))
        self._job = worker
        self._job_command = text
        self.set_run_state(RunState.THINKING)
        self.pool.start(worker)

    def generate_command(self, text: str, ai: AiRoute) -> None:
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
        worker.signals.finished.connect(lambda result: self._on_proposal(result, ai))
        worker.signals.failed.connect(self._on_generator_failed)
        self._start_ai_job(worker, text)

    def _on_proposal(self, result: Proposal | GeneratorError, ai: AiRoute) -> None:
        if isinstance(result, GeneratorError):
            self._note("AI generator failed")
            self.output.append_line(result.message, OutputKind.STDERR)
            return
        self.output.append_line(router.format_proposal(result), OutputKind.AI)
        if result.cannot:
            self._note(clip(result.explanation or "cannot", 200))
            return
        self._proposal = result.command
        self._proposal_serial += 1
        self.output.append_link("  edit instead (Alt+E)", f"{EDIT_SCHEME}:{self._proposal_serial}")
        self.run_shell(result.command, "ai", ai_risk_hint=router.risk_hint(ai))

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

        def job(ctx: JobContext) -> None:
            try:
                for event in generator.answer(prompt, cancel):
                    if ctx.cancelled:
                        return
                    if event.kind == "header":
                        ctx.emit(f"[AI via {event.provider} · {event.model}]", OutputKind.SYSTEM)
                    elif event.kind == "text":
                        ctx.emit(event.text, OutputKind.AI)
                    else:
                        ctx.emit(event.text, OutputKind.STDERR)
            except GeneratorError as e:
                if not ctx.cancelled:
                    ctx.emit(e.message, OutputKind.STDERR)

        worker = Worker(job, name="answer", on_cancel=cancel.set)
        worker.signals.output.connect(
            lambda chunk, kind: self._on_answer_output(worker, chunk, kind)
        )
        worker.signals.failed.connect(self._on_generator_failed)
        self._start_ai_job(worker, text)

    def _on_answer_output(self, worker: Worker, text: str, kind: str) -> None:
        if worker is not self._job:
            return  # stopped: drop anything still in flight
        if kind == OutputKind.AI:
            self.output.feed(text, OutputKind.AI)
            return
        self.output.end_stream()
        self.output.append_line(
            text, OutputKind.AI if kind == OutputKind.SYSTEM else OutputKind.STDERR
        )
        if kind == OutputKind.SYSTEM and not self.output.at_line_start():
            self.output.append("\n")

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
        self._note(f"opened in {term.handoff_terminal}")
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

        summarizer, cwd, turn = OutputSummarizer(), self.session.cwd, self.turns.current

        def job(ctx: JobContext) -> ResultSummary:
            def on_output(text: str, stream: Stream) -> None:
                summarizer.feed(text)
                ctx.emit(text, OutputKind.STDERR if stream is Stream.STDERR else OutputKind.STDOUT)

            result = runner.run(on_output)
            ctx.emit(result.footer(), OutputKind.SYSTEM)
            return summarizer.summary(result.returncode, cwd)  # stats listed names: off the GUI

        worker = Worker(job, name=command, on_cancel=runner.stop)
        worker.signals.output.connect(self._on_job_output)
        worker.signals.finished.connect(lambda summary: self._on_command_summary(turn, summary))
        worker.signals.failed.connect(self._on_job_failed)
        worker.signals.done.connect(lambda: self._on_job_done(worker))
        if not self.output.at_line_start():
            self.output.append("\n")  # output starts below the echoed prompt line
        self._output_tail.reset()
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
            self._output_tail.feed(text)

    def _on_job_failed(self, message: str) -> None:
        self.output.end_stream()
        self.output.append_line(message, OutputKind.STDERR)

    def _on_job_done(self, worker: Worker) -> None:
        if worker is not self._job:
            return  # a Jev lookup abandoned by Stop finishing late: nothing to reset
        self.output.end_stream()
        self._job = None
        self._job_command = ""
        self.set_run_state(RunState.IDLE)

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
            self.settings_dialog = SettingsDialog(self)
        self.settings_dialog.open()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        # Enough for the full SIGINT → SIGTERM → SIGKILL escalation.
        wait_ms = int((2 * self._config.terminal.stop_grace_s + 1) * 1000)
        if not self.pool.shutdown(wait_ms):
            log.warning("background jobs still running at close")
        finished = self.turns.finish()
        if finished is not None:
            self.turns.persist(finished)  # the pool is gone: one small write on the way out
        self.jev.close()
        self.generator.close()
        super().closeEvent(event)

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

    def _save_command(self, command: str) -> None:
        saver = self.command_history
        if saver.path is not None:
            self.pool.start(Worker(lambda ctx: saver.append(command), name="history"))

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
