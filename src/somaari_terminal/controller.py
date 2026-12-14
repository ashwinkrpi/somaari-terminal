"""What happens to each submitted line, for any front end (GUI window or CLI). No GUI imports.

Input goes through router.py: builtins (cd, export, …) → detector (URL, path, search, app,
shell), then Jev for anything the detector can't place. A confident shell_request goes to the
generator for one proposed command, which is shown and then treated like any other command with
origin "ai"; ask_ai streams a text answer and never runs anything. Every shell command goes
through security.validate(): allow runs, confirm asks first, block never runs. Approved commands
go to the front end's hand-off (full-screen programs, root shells) or the PTY executor; the rest
open detached via openers. One foreground job (command, Jev lookup or AI answer) at a time.

The controller owns the Session, the turn history, the shell-history list, the favourites and
the AI clients. It never starts threads, timers or event loops: blocking work is handed to the
front end as a Job (FrontEnd.start_job / run_background), which the GUI runs on its worker pool
and the CLI runs inline. Everything else here runs on the front end's own thread.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from somaari_terminal import openers, profiling, router, security, shell_history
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
from somaari_terminal.builtins import Action, BuiltinResult, LineKind, run_builtin
from somaari_terminal.candidates import Candidate
from somaari_terminal.config import AppConfig, app_paths, get_config
from somaari_terminal.context import (
    build_generator_context,
    build_jev_state,
    recent_paths,
    recent_turns,
)
from somaari_terminal.detector import DetectContext, find_app, find_url
from somaari_terminal.executor import CommandRunner, Stream, handoff_reason
from somaari_terminal.favourites import FAVOURITES_FILE, Favourites
from somaari_terminal.history import OutputSummarizer, ResultSummary, Turn, TurnHistory, clip
from somaari_terminal.models import AiRoute, Gate, Intent, RouteDecision
from somaari_terminal.output import OutputKind, display_path
from somaari_terminal.redact import redact_text
from somaari_terminal.session import Session

log = logging.getLogger(__name__)

CHOOSE_SCHEME = "choose"  # target chooser link hrefs: choose:<serial>:<candidate id>
ACTION_SCHEME = "act"  # action choosers: act:<serial>:<router.ChooserOption.action>
EDIT_SCHEME = "edit"  # edit:<serial> puts that AI proposal into the input
MAX_CHOICE_KEYS = 9  # options that answer to a number key
# somaari-terminal's own builtins: not shell commands, so not written to the shell's history file.
APP_ONLY_BUILTINS = frozenset({"about", "help"})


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


OLLAMA_OFF = "Ollama: off"
OLLAMA_OK = "Ollama: ok"
OLLAMA_DOWN = "Ollama not running"
OLLAMA_PENDING = "Ollama: …"


class JobContext(Protocol):
    """What a job function gets from the front end that runs it."""

    @property
    def cancelled(self) -> bool: ...

    def emit(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None: ...

    def set_secret(self, reading: bool) -> None: ...


class Job:
    """One piece of blocking foreground work, run by the front end (off its UI thread, or inline).

    `fn(ctx)` blocks; the callbacks are delivered on the front end's own thread, in this order:
    on_output/on_secret while it runs, then on_finished(result) (not when cancelled or failed)
    or on_failed(message), then on_done() always.
    """

    def __init__(
        self,
        fn: Callable[[JobContext], Any],
        name: str,
        *,
        on_cancel: Callable[[], None] | None = None,
        on_output: Callable[[str, str], None] | None = None,
        on_secret: Callable[[bool], None] | None = None,
        on_finished: Callable[[Any], None] | None = None,
        on_failed: Callable[[str], None] | None = None,
        on_done: Callable[[], None] | None = None,
    ):
        self.fn = fn
        self.name = name
        self.on_cancel = on_cancel
        self.on_output = on_output
        self.on_secret = on_secret
        self.on_finished = on_finished
        self.on_failed = on_failed
        self.on_done = on_done
        self.handle: Any = None  # the front end's own handle (the GUI's Worker)
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        if self.handle is not None:
            self.handle.cancel()  # also runs on_cancel
        elif self.on_cancel is not None:
            self.on_cancel()

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled or bool(getattr(self.handle, "is_cancelled", False))


@dataclass(frozen=True)
class Opened:
    """What a front end did with an open/search decision."""

    message: str  # shown to the user
    opened: str = ""  # kept in the turn (a later "open that one" can find it)
    note: str = ""  # the turn's note


def open_on_desktop(
    decision: RouteDecision,
    cfg: AppConfig,
    cwd: Path,
    env: dict[str, str],
    apps: openers.AppRegistry,
) -> Opened:
    """Open a URL, file, folder, app or web search with the desktop's own tools (detached)."""
    if decision.intent is Intent.URL and decision.target:
        openers.open_url(decision.target, cfg.browser, cwd, env)
        return Opened(f"opening {decision.target}", opened=decision.target)
    if decision.intent in (Intent.FILE, Intent.DIRECTORY) and decision.target:
        path = Path(decision.target)
        openers.open_path(path, cwd, env)
        return Opened(
            f"opening {display_path(path, Path.home())}",
            opened=str(path if path.is_absolute() else cwd / path),
        )
    if decision.intent is Intent.APPLICATION and decision.application:
        app = apps.find(decision.application)
        if app is None:
            raise openers.OpenerError(f"{decision.application} is not installed")
        openers.launch_app(app, cwd, env)
        return Opened(f"launching {app.name}", opened=app.name)
    if decision.intent is Intent.WEB_SEARCH and decision.search_query:
        openers.web_search(decision.search_query, cfg.search, cfg.browser, cwd, env)
        return Opened(
            f"searching {cfg.search.engine}: {decision.search_query}", note="searched the web"
        )
    raise openers.OpenerError(f"can't open {decision.intent.value} yet")


class FrontEnd(Protocol):
    """What the controller needs from a front end. Every method is called on its UI thread."""

    # --- output ---
    def show_line(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None: ...

    def show_link(self, text: str, href: str) -> None:
        """A chooser option or the "edit instead" link; chosen via Controller.activate(href)."""

    def feed(self, text: str, kind: OutputKind) -> None:
        """Streamed output (a command's, or an AI answer's): may hold partial lines."""

    def end_stream(self) -> None: ...

    def fresh_line(self) -> None:
        """Start a new line unless the output is already at the start of one."""

    def clear_output(self) -> None: ...

    def columns_rows(self) -> tuple[int, int]: ...

    # --- input ---
    def set_input(self, text: str) -> None:
        """Put `text` into the command line, for the user to edit or send."""

    def recall_history(self) -> Sequence[str]: ...

    def set_history(self, entries: list[str], recall: list[str] | None) -> None:
        """The shell-history list changed; `recall` (when given) is the new Up/Down list."""

    def set_choice_count(self, count: int) -> None: ...

    def set_secret(self, reading: bool) -> None:
        """The running command started/stopped reading a password."""

    # --- state ---
    def set_run_state(self, state: RunState) -> None: ...

    def status_changed(self) -> None:
        """ai_status / generator_status / ollama_text changed."""

    def cwd_changed(self, cwd: Path) -> None: ...

    # --- work ---
    def start_job(self, job: Job) -> None: ...

    def run_background(
        self,
        fn: Callable[[], Any],
        name: str,
        on_result: Callable[[Any], None] | None = None,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Small side work (saving history, probing Ollama) that must not block the UI."""

    def start_command(self, command: str) -> None:
        """Run an approved command in the PTY: normally Controller.run_in_pty(command)."""

    def hand_off(self, command: str, reason: str) -> str | None:
        """Run an approved full-screen/root-shell command on a real terminal.

        Returns the note for the turn, or None when it could not be started (already reported).
        """

    def confirm(self, result: security.ValidationResult) -> None:
        """Show why `result.command` needs approval (or is blocked); then call
        Controller.confirm_done(result, accepted)."""

    def open_target(self, decision: RouteDecision) -> Opened:
        """Open a URL/file/folder/app/web search. Raises openers.OpenerError."""

    def pick_file(self) -> None:
        """ "Open file…": let the user pick one, then call Controller.open_file(path)."""

    def copy_text(self, text: str) -> None: ...

    def close(self) -> None: ...


class Controller:
    def __init__(self, ui: FrontEnd, config: AppConfig | None = None):
        self.ui = ui
        self.config = config or get_config()
        self.session = Session.create()
        self.apps = openers.AppRegistry.from_config(self.config.applications)
        self.jev = JevClient(self.config)
        self.generator = Generator(self.config)
        self.retired: list = []  # clients replaced by a settings change; closed at exit
        self.job: Job | None = None
        self.job_command = ""
        self.runner: CommandRunner | None = None  # the running shell command (takes input)
        self.run_state = RunState.IDLE
        self.ai_status = self._initial_ai_status()
        self.generator_status: str = GenStatus.NONE
        self.ollama_text = OLLAMA_OFF
        self.ollama_checking = False
        self.jev_called = False  # a Jev request was made this session (status came from it)
        self._init_generator_status(notify=False)
        self._timing: profiling.InputTimer | None = None  # --profile: the line being handled
        self._confirming = False
        self._chooser: dict[str, Candidate] = {}  # the current target chooser, by candidate id
        self._actions: dict[str, router.ChooserOption] = {}  # the current action chooser
        self._choice_keys: list[str] = []  # hrefs of the open chooser, in number-key order
        self.chooser_serial = 0
        self._action_request = ""  # the request behind the current action chooser
        self._chooser_ai: AiRoute | None = None  # Jev's answer behind it (risk hint)
        self.proposal = ""  # the last AI-proposed command (the edit link)
        self.proposal_serial = 0
        self.output_tail = OutputTail(self.config.privacy.output_chars)  # "summarise that"
        hist, history_dir = self.config.history, app_paths().history_dir
        self.turns = TurnHistory(hist.max_turns, history_dir if hist.persist else None)
        # The login shell's history file (shell_history.py): found now (a few small rc files,
        # read once), its contents read by reload_shell_history().
        self.shell_history = shell_history.locate(hist.shell_history_file, self.session.env)
        self.shell_entries: list[str] = []  # what the file holds (+ commands run since)
        self._session_lines: list[str] = []  # lines typed here: recall keeps those not in it
        self._run_unsaved: list[str] = []  # run here but not written (saving off / no file)
        self._unrecorded = False  # the current line was typed with a leading space
        self._history_serial = 0  # commands recorded so far: a read older than that is stale
        self._history_writer = shell_history.Appender()
        self.favourites = Favourites(app_paths().data_dir / FAVOURITES_FILE)
        self.favourites.load()  # small file, read once
        self.help_text: str | None = None  # a front end's own `help` text (default: builtins')

    def start(self) -> None:
        """The front end is ready: show the first state and read the shell history."""
        self.reload_shell_history()
        self.ui.cwd_changed(self.session.cwd)
        self.set_run_state(RunState.IDLE)
        self.ui.status_changed()

    # --- state -----------------------------------------------------------------------------

    def set_run_state(self, state: RunState) -> None:
        self.run_state = state
        self.ui.set_run_state(state)

    def set_ai_status(self, status: AiStatus) -> None:
        self.ai_status = status
        self.ui.status_changed()

    def _initial_ai_status(self) -> AiStatus:
        ok, reason = jev_available(self.config)
        if ok:
            return AiStatus.READY
        return AiStatus.OFFLINE if reason == "no key" else AiStatus.OFF

    def set_generator_status(self, text: str) -> None:
        """A GenStatus, or `provider · model` of the provider that answered last."""
        self.generator_status = str(text)
        self.ui.status_changed()

    def set_ollama_status(self, status: tuple[bool, str] | None) -> None:
        """None = off (never contacted); (ok, reason) from the probe or a generator attempt."""
        if status is None:
            self.ollama_text = OLLAMA_OFF
        elif status[0]:
            self.ollama_text = OLLAMA_OK
        else:
            self.ollama_text = OLLAMA_DOWN
        self.ui.status_changed()

    def _init_generator_status(self, notify: bool = True) -> None:
        """From config and keys only; Ollama's state comes from its probe (check_ollama)."""
        enabled = self.config.ollama.enabled
        if self.generator.cloud_ready():
            self.generator_status = str(GenStatus.READY)
        else:
            self.generator_status = str(GenStatus.CHECKING if enabled else GenStatus.NONE)
        self.ollama_text = OLLAMA_PENDING if enabled else OLLAMA_OFF
        if notify:
            self.ui.status_changed()

    def check_ollama(self) -> None:
        """Probe Ollama in the background. Nothing if it is off or a probe is under way."""
        if not self.config.ollama.enabled or self.ollama_checking:
            return
        generator = self.generator
        self.ollama_checking = True
        self.ui.run_background(
            lambda: generator.ollama_status(),
            "ollama-status",
            on_result=self._on_ollama_status,
            on_done=lambda: setattr(self, "ollama_checking", False),
        )

    def _on_ollama_status(self, status: tuple[bool, str] | None) -> None:
        self.set_ollama_status(status)
        if self.generator_status in (GenStatus.CHECKING, GenStatus.NONE, GenStatus.READY):
            ready = bool(status and status[0]) or self.generator.cloud_ready()
            self.set_generator_status(GenStatus.READY if ready else GenStatus.NONE)

    def _note_generator_attempts(self, attempts) -> None:
        """Ollama's state as a generator call just saw it (no extra request)."""
        for attempt in attempts:
            if attempt.provider != "ollama":
                continue
            if attempt.kind == "ok":
                self.set_ollama_status((True, "ok"))
            elif attempt.kind in ("offline", "unavailable") and self.config.ollama.enabled:
                self.set_ollama_status((False, attempt.detail))

    def _on_generator_error(self, error: GeneratorError) -> None:
        self._note_generator_attempts(error.attempts)
        tried = [a for a in error.attempts if a.kind != "unavailable"]
        self.set_generator_status(GenStatus.FAILED if tried else GenStatus.NONE)

    @property
    def taking_input(self) -> bool:
        """A command is running: lines typed now go to it, not to the router."""
        return self.run_state in (RunState.RUNNING, RunState.STOPPING)

    @property
    def choice_count(self) -> int:
        return len(self._choice_keys)

    # --- input -----------------------------------------------------------------------------

    def feed_stdin(self, line: str) -> bool:
        """A line typed while a command runs goes to it, never to the router or history.

        The terminal echoes it (or, for a password, doesn't); it is not logged or saved.
        False when no command is taking input (the line is then an ordinary request).
        """
        runner = self.runner
        if runner is None or not self.taking_input:
            return False
        if not runner.write_input(line.encode() + b"\n"):
            self.ui.show_line("input not delivered to the command", OutputKind.WARNING)
        return True

    def eof(self) -> None:
        """Ctrl+D on an empty line: end of input for a running command, else close."""
        if self.runner is not None:
            self.runner.write_input(b"\x04")
        elif self.job is None:
            self.ui.close()

    def submit(self, command: str) -> None:
        """Route one submitted line (already echoed by the front end)."""
        if not command.strip():
            return
        self.expire_chooser()  # a new request makes earlier choices stale
        if self.job is not None:
            self.ui.show_line(
                f"busy: `{self.job_command}` is still running — press Stop or Ctrl+C first",
                OutputKind.WARNING,
            )
            self.ui.set_input(command)  # refuse, but keep what they typed
            return
        self._timing = profiling.start_input()
        # ` cmd` (typed with a leading space) and whatever it leads to stay out of history.
        self._unrecorded = not shell_history.should_save(command)
        self._begin_turn(command)
        ctx = DetectContext.create(self.session.cwd, self.session.env, self.config, self.apps)
        outcome = router.route_local(command, self.session, self.ui.recall_history(), ctx)
        self._time_step("route")
        if outcome is None:
            self.route_with_ai(command.strip())
        elif outcome.builtin is not None:
            self._note_route("builtin", "user")
            if command.split()[0] not in APP_ONLY_BUILTINS:
                self.record_command(command)
            self.show_builtin(outcome.builtin)
        elif outcome.decision is not None:
            self._note_route(outcome.decision.intent.value, outcome.decision.source)
            self._carry_out(outcome.decision, command)
        self._finish_timing()

    def _carry_out(self, decision: RouteDecision, typed: str) -> None:
        if decision.intent is Intent.SHELL:
            # Only detector decisions reach here with SHELL: the command is what was typed.
            self.run_shell(decision.command or typed)
        elif decision.intent is Intent.UNKNOWN:
            if decision.reason:
                self.ui.show_line(decision.reason, OutputKind.STDERR)
        elif decision.intent is Intent.HELP:
            self.run_builtin("help")
        else:
            try:
                self._open(decision)
            except openers.OpenerError as e:
                self.ui.show_line(str(e), OutputKind.STDERR)

    # --- Jev ---------------------------------------------------------------------------------

    def route_with_ai(self, text: str) -> None:
        """Ask Jev as a job; the front end stays responsive and stop() cancels the wait.

        Text holding a likely secret never leaves the machine: a local-only chooser instead.
        """
        if router.secret_guard(text) is not None:
            self._note_route("secret", "user")
            self._show_secret_guard(text)
            return
        ok, reason = jev_available(self.config)
        if not ok:
            self._on_ai_routed(router.unavailable(reason), text=text)
            return
        cwd, env, cfg, apps, client, generator = (
            self.session.cwd,
            dict(self.session.env),
            self.config,
            self.apps,
            self.jev,
            self.generator,
        )
        turns = self._previous_turns()

        def fn(ctx: JobContext) -> tuple[router.RouteOutcome, bool, tuple[bool, str] | None]:
            state = build_jev_state(text, cwd, env, cfg, apps, recent_turns(turns, cfg))
            gatherer = router.make_gatherer(cwd, env, cfg, apps, recent_paths(turns))
            generator_ok, _ = generator.available()  # config/keys; may probe local Ollama
            # Why there is none, when Ollama is on (the probe above is cached: no new request).
            ollama = None if generator_ok else generator.ollama_status()
            outcome = router.route_ai(text, state, client, cfg, gatherer, generator_ok)
            return outcome, generator_ok, ollama

        job = Job(
            fn,
            "jev",
            on_finished=lambda result: self._on_ai_routed(*result, text=text),
            on_failed=self._on_ai_failed,
        )
        job.on_done = lambda: self._on_job_done(job)
        self.job = job
        self.job_command = text
        self.jev_called = True
        self.set_run_state(RunState.ROUTING)
        self.ui.start_job(job)
        self._time_step("routing shown")

    def _on_ai_routed(
        self,
        outcome: router.RouteOutcome,
        generator_ok: bool = True,
        ollama: tuple[bool, str] | None = None,
        text: str = "",
    ) -> None:
        self._time_step("jev")
        show = self.ui.show_line
        if ollama is not None:
            self.set_ollama_status(ollama)
        if outcome.kind is router.OutcomeKind.UNAVAILABLE:
            self._note_route("unavailable", "user")
            off = outcome.error_kind in ("disabled", "cloud off")
            self.set_ai_status(AiStatus.OFF if off else AiStatus.OFFLINE)
            if text and len(text.split()) == 1:
                show(f"`{text}` isn't an installed command, file or URL", OutputKind.STDERR)
            show(outcome.message, OutputKind.WARNING)
            return
        if outcome.kind is router.OutcomeKind.ERROR or outcome.ai is None:
            self._note_route("error", "jev")
            self.set_ai_status(AiStatus.ERROR)
            show(outcome.message or router.BAD_DECISION_MESSAGE, OutputKind.STDERR)
            return
        self.set_ai_status(AiStatus.OK)
        if not generator_ok:
            self.set_generator_status(GenStatus.NONE)
        ai = outcome.ai
        self._note_route(ai.jev_intent if ai.gate is Gate.ACT else "not sure", "jev")
        for line in router.decision_lines(ai, outcome, self.config.ui.show_decisions):
            show(line, OutputKind.SYSTEM)
        if ai.gate is Gate.ACT:
            if outcome.no_generator:
                if ollama is not None and not ollama[0]:
                    show(ollama[1], OutputKind.WARNING)  # Part E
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
                show(outcome.note, OutputKind.SYSTEM)
            else:
                show(
                    f"{router.CHOICE_LABELS[ai.jev_intent]}: arrives in a later stage — "
                    "type the command, path or URL for now.",
                    OutputKind.SYSTEM,
                )
            return
        if ai.gate is Gate.UNSURE:
            show(router.UNSURE_MESSAGE, OutputKind.SYSTEM)
        self._show_low_confidence(text, ai, generator_ok)

    def _on_ai_failed(self, message: str) -> None:
        # route_ai maps Jev failures itself; this is an unexpected bug (already logged).
        self.set_ai_status(AiStatus.ERROR)
        self.ui.show_line(router.BAD_DECISION_MESSAGE, OutputKind.STDERR)

    # --- choosers --------------------------------------------------------------------------

    def _show_target_choices(self, choices: tuple[Candidate, ...]) -> None:
        """Numbered options. Only ids in this chooser's own map can ever be opened from it."""
        self.expire_chooser()
        self.chooser_serial += 1
        self._chooser = {c.id: c for c in choices}
        self.ui.show_line(router.CHOOSE_TARGET_MESSAGE, OutputKind.SYSTEM)
        hrefs = []
        for i, candidate in enumerate(choices, 1):
            href = f"{CHOOSE_SCHEME}:{self.chooser_serial}:{candidate.id}"
            self.ui.show_link(f"  {i}) {candidate.display}", href)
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
        """An action chooser for `text`: numbered options, number keys too."""
        self.expire_chooser()
        self.chooser_serial += 1
        self._actions = {o.action: o for o in options}
        self._action_request = text
        self._chooser_ai = ai
        self.ui.show_line(header, header_kind)
        hrefs = []
        for i, option in enumerate(options, 1):
            href = f"{ACTION_SCHEME}:{self.chooser_serial}:{option.action}"
            self.ui.show_link(f"  {i}) {option.label}", href)
            hrefs.append(href)
        self._set_choice_keys(hrefs)

    def _show_low_confidence(self, text: str, ai: AiRoute, generator_ok: bool) -> None:
        """Part E: Run as shell / Web search / Open file… / Open URL / Launch app / Ask AI /
        Cancel, ranked by Jev's probabilities; URL/app only when the text names one."""
        ctx = DetectContext.create(self.session.cwd, self.session.env, self.config, self.apps)
        options = router.chooser_options(
            ai, url=find_url(text, ctx), app=find_app(text, ctx), generator_ok=generator_ok
        )
        self._show_actions(text, options, router.CHOOSE_ACTION_MESSAGE, ai=ai)

    def _set_choice_keys(self, hrefs: list[str]) -> None:
        self._choice_keys = hrefs[:MAX_CHOICE_KEYS]
        self.ui.set_choice_count(len(self._choice_keys))

    def choose_number(self, number: int) -> bool:
        """Option n of the open chooser. True if something was acted on."""
        if 1 <= number <= len(self._choice_keys):
            return self.activate(self._choice_keys[number - 1])
        return False

    def activate(self, href: str) -> bool:
        """A chooser option or edit link was picked. True if it was current and acted on."""
        scheme, _, rest = href.partition(":")
        serial, _, key = rest.partition(":")
        if scheme == EDIT_SCHEME:
            if serial == str(self.proposal_serial) and self.proposal:
                self.edit_proposal()
                return True
            self.ui.show_line("that proposal has expired", OutputKind.SYSTEM)
            return False
        current = serial == str(self.chooser_serial)
        if scheme == ACTION_SCHEME and current and key in self._actions:
            self._run_action(key)
            return True
        candidate = self._chooser.get(key) if current else None
        if scheme != CHOOSE_SCHEME or candidate is None:
            self.ui.show_line("that choice has expired — type the request again", OutputKind.SYSTEM)
            return False
        self.expire_chooser()
        self._note_route(candidate.kind, "user")
        self._carry_out(router.candidate_decision(candidate), "")
        return True

    def expire_chooser(self) -> None:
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
        self.expire_chooser()
        if action in ("shell", "generate", "ask") and self.job is not None:
            self.ui.show_line(
                f"busy: `{self.job_command}` is still running — press Stop or Ctrl+C first",
                OutputKind.WARNING,
            )
            return
        if action != "cancel":
            self._note_route(action, "user")
        if action == "search":
            query = router.web_query(text, self.config.search.prefixes)
            decision = RouteDecision(intent=Intent.WEB_SEARCH, source="user", search_query=query)
            self._carry_out(decision, text)
        elif action == "type":
            self.ui.set_input(text)
            self.ui.show_line("type the command you want and press Enter", OutputKind.SYSTEM)
        elif action == "shell":
            # Exactly what was typed, as the user's own command: the user-origin policy applies.
            self.run_shell(text, "user")
        elif action == "generate":
            self.generate_command(text, ai)
        elif action == "ask":
            self.answer(text)
        elif action == "file":
            self.ui.pick_file()
        elif action == "url":
            self._carry_out(RouteDecision(intent=Intent.URL, source="user", target=option.arg), "")
        elif action == "app":
            decision = RouteDecision(
                intent=Intent.APPLICATION, source="user", application=option.arg
            )
            self._carry_out(decision, "")
        else:
            self.ui.show_line("cancelled — nothing was run", OutputKind.SYSTEM)

    def open_file(self, path: str) -> None:
        """The file picked for "Open file…": opened like `open <path>`."""
        if path:
            self._carry_out(RouteDecision(intent=Intent.FILE, source="user", target=path), "")

    # --- generator -------------------------------------------------------------------------

    def _start_ai_job(self, job: Job, text: str) -> None:
        job.on_done = lambda: self._on_job_done(job)
        self.job = job
        self.job_command = text
        self.set_run_state(RunState.THINKING)
        self.ui.start_job(job)
        self._time_step("thinking shown")

    def generate_command(self, text: str, ai: AiRoute | None) -> None:
        """Ask the generator for one command (a job); then the normal policy path."""
        recent = recent_turns(self._previous_turns(), self.config)
        gen_ctx = build_generator_context(text, self.session.cwd, self.config, recent)
        generator, cancel = self.generator, threading.Event()

        def fn(ctx: JobContext) -> Proposal | GeneratorError:
            try:
                return generator.generate_command(gen_ctx, cancel)
            except GeneratorError as e:
                return e

        job = Job(
            fn,
            "generator",
            on_cancel=cancel.set,
            on_finished=lambda result: self._on_proposal(result, ai, text),
            on_failed=self._on_generator_failed,
        )
        self._start_ai_job(job, text)

    def _on_proposal(
        self, result: Proposal | GeneratorError, ai: AiRoute | None, text: str = ""
    ) -> None:
        self._time_step("proposal")
        if isinstance(result, GeneratorError):
            self._show_generator_error(result, text)
            return
        self._note_generator_attempts(result.attempts)
        self.set_generator_status(f"{result.provider} · {result.model}")
        self.ui.show_line(router.format_proposal(result), OutputKind.AI)
        if result.cannot:
            self._note(clip(result.explanation or "cannot", 200))
            return
        self.proposal = result.command
        self.proposal_serial += 1
        self.ui.show_link("  edit instead (Alt+E)", f"{EDIT_SCHEME}:{self.proposal_serial}")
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
        self.ui.show_line(error.message, kind)

    def _on_generator_failed(self, message: str) -> None:
        # generate_command/answer report provider failures themselves; this is a bug.
        self.ui.end_stream()
        self.ui.show_line(BAD_PROPOSAL_MESSAGE, OutputKind.STDERR)

    def edit_proposal(self) -> bool:
        """The last proposal goes into the input to change and send.

        Sent from the input it is the user's own command (user-origin policy): they read it.
        """
        if not self.proposal:
            return False
        self.ui.set_input(self.proposal)
        return True

    def answer(self, text: str) -> None:
        """ask_ai: stream a text answer to the front end. There is no execution path here."""
        recent = recent_turns(self._previous_turns(), self.config)
        prompt = answer_input(text, self.output_tail.text, self.config, recent)
        self._note("answered by AI (answer not kept)")
        generator, cancel = self.generator, threading.Event()

        def fn(ctx: JobContext) -> str | GeneratorError | None:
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

        job = Job(
            fn,
            "answer",
            on_cancel=cancel.set,
            on_finished=lambda result: self._on_answer_done(result, text),
            on_failed=self._on_generator_failed,
        )
        job.on_output = lambda chunk, kind: self._on_answer_output(job, chunk, kind)
        self._start_ai_job(job, text)

    def _on_answer_output(self, job: Job, text: str, kind: str) -> None:
        if job is not self.job:
            return  # stopped: drop anything still in flight
        self._time_step("first token" if kind == OutputKind.AI else "answer header")
        if kind == OutputKind.AI:
            self.ui.feed(text, OutputKind.AI)
            return
        self.ui.end_stream()
        self.ui.show_line(text, OutputKind.AI if kind == OutputKind.SYSTEM else OutputKind.STDERR)
        if kind == OutputKind.SYSTEM:
            self.ui.fresh_line()

    def _on_answer_done(self, result: str | GeneratorError | None, text: str) -> None:
        if isinstance(result, GeneratorError):
            self.ui.end_stream()
            self._show_generator_error(result, text)
        elif result:
            self.set_generator_status(result)

    # --- shell -----------------------------------------------------------------------------

    def run_shell(
        self, command: str, origin: security.Origin = "user", ai_risk_hint: bool = False
    ) -> None:
        """The one way into the shell: policy check, then confirmation if needed, then run.

        `ai_risk_hint` (Jev judged the request destructive) can only raise allow → confirm.
        """
        ctx = security.SecurityContext.create(
            self.session.cwd, self.session.env, self.config.security
        )
        result = security.validate(command, origin, ctx, ai_risk_hint=ai_risk_hint)
        self._time_step("policy")
        self._note_command(command)
        if result.verdict is security.Verdict.ALLOW:
            self._dispatch(result)
            return
        if result.verdict is security.Verdict.BLOCK:
            self._note("blocked")
            self.ui.show_line(f"blocked: {result.reasons[0]}", OutputKind.STDERR)
        self._confirming = True
        self.ui.confirm(result)
        self._time_step("confirm shown")

    def confirm_done(self, result: security.ValidationResult, accepted: bool) -> None:
        """The front end's answer to confirm(). Only a CONFIRM verdict can be approved."""
        self._confirming = False
        if result.verdict is security.Verdict.CONFIRM:
            if accepted:
                self._dispatch(result)
            else:
                self._note("cancelled")
                self.ui.show_line("cancelled — nothing was run", OutputKind.SYSTEM)
                self.ui.set_input(result.command)  # keep it so it can be edited
        self._finish_timing()

    def _dispatch(self, result: security.ValidationResult) -> None:
        """Run a command the policy allowed or the user approved."""
        command, term = result.command, self.config.terminal
        self.record_command(command)
        # sudo… runs here (password typed into the input) unless configured to hand off; only
        # full-screen programs, also under sudo, and root shells need a real terminal.
        reason = (
            "privileged"
            if result.privileged and term.privileged_in_handoff
            else handoff_reason(command, term.handoff_programs, term.handoff_programs_no_args)
        )
        if reason:
            note = self.ui.hand_off(command, reason)
            if note:
                self._time_step("handed off")
                self._note(note)
        else:
            self.ui.start_command(command)

    def _open(self, decision: RouteDecision) -> None:
        done = self.ui.open_target(decision)
        if done.opened:
            self._note_opened(done.opened)
        if done.note:
            self._note(done.note)
        self._time_step("launched")
        self.ui.show_line(done.message, OutputKind.SYSTEM)

    def run_builtin(self, command: str) -> bool:
        result = run_builtin(command, self.session, self.ui.recall_history())
        if result is None:
            return False
        self.show_builtin(result)
        return True

    def show_builtin(self, result: BuiltinResult) -> None:
        if result.is_help and self.help_text is not None:  # this front end's own help
            result.lines = [(line, LineKind.SYSTEM) for line in self.help_text.splitlines()]
        turn = self.turns.current
        if turn is not None and result.lines:
            turn.result = ResultSummary(
                head=[clip(redact_text(t), 200) for t, _ in result.lines[:3]],
                lines=len(result.lines),
            )
        for text, kind in result.lines:
            self.ui.show_line(text, OutputKind(kind))
        if result.cwd_changed:
            self.ui.cwd_changed(self.session.cwd)
        if result.action is Action.CLEAR:
            self.ui.clear_output()
        elif result.action is Action.EXIT:
            self.ui.close()
        elif result.action is Action.COPY:
            self.ui.copy_text(result.clipboard)

    def run_in_pty(self, command: str) -> None:
        """Start an approved command in the PTY executor as the foreground job."""
        columns, rows = self.ui.columns_rows()
        runner = CommandRunner(
            command,
            self.session.cwd,
            self.session.env,
            shell=self.config.terminal.shell,
            stop_grace_s=self.config.terminal.stop_grace_s,
            columns=columns,
            rows=rows,
        )

        summarizer, cwd, turn = OutputSummarizer(), self.session.cwd, self.turns.current

        def fn(ctx: JobContext) -> ResultSummary:
            def on_output(text: str, stream: Stream) -> None:
                summarizer.feed(text)
                ctx.emit(text, OutputKind.STDERR if stream is Stream.STDERR else OutputKind.STDOUT)

            result = runner.run(on_output, ctx.set_secret)
            ctx.emit(result.footer(), OutputKind.SYSTEM)
            return summarizer.summary(result.returncode, cwd)  # stats listed names: off the UI

        job = Job(
            fn,
            command,
            on_cancel=runner.stop,
            on_output=self._on_job_output,
            on_secret=self._on_secret,
            on_finished=lambda summary: self._on_command_summary(turn, summary),
            on_failed=self._on_job_failed,
        )
        job.on_done = lambda: self._on_job_done(job)
        self.ui.fresh_line()  # output starts below the echoed prompt line
        self.output_tail.reset()
        self.job = job
        self.job_command = command
        self.runner = runner
        self.set_run_state(RunState.RUNNING)
        self.ui.start_job(job)
        self._time_step("job started")

    def _on_job_output(self, text: str, kind: str) -> None:
        self._time_step("first output")
        if kind == OutputKind.SYSTEM:  # the footer
            self.ui.end_stream()
            self.ui.show_line(text, OutputKind.SYSTEM)
        else:
            self.ui.feed(text, OutputKind(kind))
            self.output_tail.feed(text)

    def _on_secret(self, reading: bool) -> None:
        self.ui.set_secret(reading and self.runner is not None)

    def _on_job_failed(self, message: str) -> None:
        self.ui.end_stream()
        self.ui.show_line(message, OutputKind.STDERR)

    def _on_job_done(self, job: Job) -> None:
        if job is not self.job:
            return  # a Jev lookup abandoned by stop() finishing late: nothing to reset
        self.ui.end_stream()
        self.job = None
        self.job_command = ""
        self.runner = None
        self.set_run_state(RunState.IDLE)
        self._finish_timing()

    def stop(self) -> None:
        if self.job is None:
            return
        if self.run_state in (RunState.ROUTING, RunState.THINKING):
            # An HTTP call can't be interrupted; drop its answer and free the prompt now.
            # (A streaming answer also sees the cancel and closes its connection.)
            self.job.cancel()  # its on_finished is then never called
            self.job = None
            self.job_command = ""
            self.ui.end_stream()
            self.set_run_state(RunState.IDLE)
            self.ui.show_line("cancelled — AI lookup abandoned", OutputKind.SYSTEM)
            self._time_step("stopped")
            self._finish_timing()
        elif self.run_state is RunState.RUNNING:
            self.set_run_state(RunState.STOPPING)
            self.job.cancel()

    # --- settings / exit -------------------------------------------------------------------

    def apply_config(self, cfg: AppConfig) -> None:
        """Use saved settings now. AI clients are rebuilt; a job already running keeps the old
        ones (closed at exit)."""
        self.config = cfg
        self.retired += [self.jev, self.generator]
        self.jev = JevClient(cfg)
        self.generator = Generator(cfg)
        self.output_tail.limit = cfg.privacy.output_chars
        if not cfg.privacy.output_chars:
            self.output_tail.reset()
        self.ai_status = self._initial_ai_status()
        self._init_generator_status()

    def close(self) -> None:
        """On the way out, once no job is running: save the last turn, close the AI clients."""
        finished = self.turns.finish()
        if finished is not None:
            self.turns.persist(finished)  # one small write
        for client in [self.jev, self.generator, *self.retired]:
            client.close()

    # --- --profile timings -------------------------------------------------------------------

    def _time_step(self, name: str) -> None:
        if self._timing is not None:
            self._timing.step(name)

    def _finish_timing(self) -> None:
        """Log the line's timings once nothing is left running or waiting on a confirmation."""
        if self._timing is None or self.job is not None or self._confirming:
            return
        turn = self.turns.current
        self._timing.finish(f"{turn.route}/{turn.source}" if turn is not None else "?")
        self._timing = None

    # --- turns -----------------------------------------------------------------------------

    def _begin_turn(self, text: str) -> None:
        """A new turn for `text`; the previous one is finished and saved in the background."""
        finished = self.turns.finish()
        if finished is not None:
            self.ui.run_background(lambda: self.turns.persist(finished), "history")
        self.turns.begin(text, self.session.cwd)

    def _previous_turns(self) -> list[Turn]:
        return self.turns.recent(self.config.history.context_turns)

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

    # --- shell history ---------------------------------------------------------------------

    def reload_shell_history(self) -> None:
        """(Re)read the shell's history file in the background: at start and when it changes."""
        hf, writer = self.shell_history, self._history_writer
        limit = self.config.history.max_commands
        if hf is None:
            self._on_shell_history([])
            return
        serial = self._history_serial
        self.ui.run_background(
            lambda: (serial, writer.read(hf, limit)),
            "shell-history",
            on_result=self._on_shell_history_read,
        )

    def _on_shell_history_read(self, result: tuple[int, list[str]]) -> None:
        serial, entries = result
        if serial != self._history_serial:
            # A command ran after this read started and may be missing from it: read again.
            self.reload_shell_history()
            return
        self._on_shell_history(entries)

    def _on_shell_history(self, entries: list[str]) -> None:
        entries = [*entries, *self._run_unsaved]  # run here, not written: kept this session
        self.shell_entries = entries
        if self._session_lines:
            saved = {shell_history.history_line(x) for x in entries}
            extra = [x for x in self._session_lines if shell_history.history_line(x) not in saved]
            recall = entries + extra
        else:
            recall = list(entries)
        self.ui.set_history(entries, recall)

    def note_recall(self, command: str) -> None:
        """A line was added to the front end's Up/Down list."""
        self._session_lines.append(command)
        del self._session_lines[: -max(self.config.history.max_commands, 1)]

    def record_command(self, command: str) -> None:
        """A command ran: list it now, and append it to the shell's history file."""
        if self._unrecorded or not shell_history.should_save(command):
            return  # ` cmd`: kept out of history, like HIST_IGNORE_SPACE
        line, keep = shell_history.history_line(command), max(self.config.history.max_commands, 1)
        self._history_serial += 1
        self.shell_entries.append(line)
        del self.shell_entries[:-keep]
        self.ui.set_history(self.shell_entries, None)
        hf, writer = self.shell_history, self._history_writer
        if hf is None or not hf.writable or not self.config.history.save_commands:
            self._run_unsaved.append(line)
            del self._run_unsaved[:-keep]
            return
        writer.queue(hf, command)  # in run order; the job may run beside an earlier one
        self.ui.run_background(writer.flush, "history")

    def save_favourites(self) -> None:
        version, items = self.favourites.snapshot()
        store = self.favourites
        self.ui.run_background(lambda: store.save(version, items), "favourites")
