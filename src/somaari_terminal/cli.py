"""Command-line front end: a line-mode prompt in the user's own terminal (SSH, no display).

Same controller as the GUI (controller.py): routing, Jev, the generator and security.validate
are shared, so nothing reaches the shell here that would not in the window. This module never
imports Qt. It is deliberately light:

- stdlib readline for line editing, Up/Down history, Ctrl+R search and Tab completion;
- plain lines with optional ANSI colour — no full-screen redraws, panels or spinners;
- nothing runs while the prompt waits: no timers, no polling, no background threads.

Jobs run inline on the main thread. While a command runs, one helper thread (blocked in
select, so no CPU) passes typed keys to it and turns Ctrl+C into a stop request; it ends with
the command. Full-screen programs, root shells and (when configured) sudo run directly on the
user's terminal instead of in a separate terminal window.
"""

from __future__ import annotations

import contextlib
import logging
import os
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, TextIO

from somaari_terminal import __version__, cli_commands, completion, openers, security
from somaari_terminal.config import AppConfig, ConfigError
from somaari_terminal.controller import (
    EDIT_SCHEME,
    Controller,
    Job,
    Opened,
    RunState,
    open_on_desktop,
)
from somaari_terminal.executor import PRIVILEGED_SHELL, ExecutorError, resolve_shell
from somaari_terminal.models import Intent, RouteDecision
from somaari_terminal.output import ORIGIN_LABELS, OutputKind, display_path, visible_command
from somaari_terminal.redact import redact_text

log = logging.getLogger(__name__)

PROMPT_NAME = "somaari"
THINKING = "thinking… (Ctrl+C cancels)"
NO_DISPLAY_NOTE = "no display here — running in command-line mode (`help` lists what works)"
OSC52_NOTE = (
    "sent to your terminal's clipboard (OSC 52) — some terminals ignore it; "
    "if nothing was copied, run `about` and copy the text by hand"
)
CONFIRM_PROMPT = "Run this? [y/N] "

# SGR colour per output kind (the terminal's own palette). STDOUT is left alone.
_COLOURS = {
    OutputKind.STDERR: "31",
    OutputKind.SYSTEM: "90",
    OutputKind.WARNING: "33",
    OutputKind.AI: "35",
    OutputKind.PROMPT: "36",
}
_RESET = "\x1b[0m"
_WORD_BREAKS = " \t\n|&;<>()"


def desktop_available(env: Mapping[str, str]) -> bool:
    """A display the desktop openers (browser, xdg-open, clipboard tools) can use."""
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def open_headless(decision: RouteDecision, cfg: AppConfig, cwd: Path) -> Opened:
    """No display: say what would have been opened instead of launching anything."""
    if decision.intent is Intent.URL and decision.target:
        if not openers.is_web_url(decision.target):
            raise openers.OpenerError(f"only http(s) URLs can be opened: {decision.target}")
        return Opened(
            f"no display — open it in your own browser: {decision.target}",
            opened=decision.target,
        )
    if decision.intent is Intent.WEB_SEARCH and decision.search_query:
        url = openers.search_url(decision.search_query, cfg.search)
        return Opened(
            f"no display — {cfg.search.engine} search, open it in your own browser: {url}",
            note="search URL shown (no display)",
        )
    if decision.intent in (Intent.FILE, Intent.DIRECTORY) and decision.target:
        path = Path(decision.target)
        full = path if path.is_absolute() else cwd / path
        if not full.exists():
            raise openers.OpenerError(f"not found: {path}")
        shown = display_path(full, Path.home())
        hint = f"ls {shown}" if full.is_dir() else f"less {shown}"
        return Opened(f"no display — it is at {shown} (try `{hint}`)", opened=str(full))
    if decision.intent is Intent.APPLICATION and decision.application:
        raise openers.OpenerError(f"can't launch {decision.application} without a display")
    raise openers.OpenerError(f"can't open {decision.intent.value} yet")


def complete_word(
    line: str, begidx: int, endidx: int, cwd: Path, env: Mapping[str, str]
) -> list[str]:
    """readline candidates for the word line[begidx:endidx], from completion.complete().

    One candidate = the completed word. Several = the choices to list, each written so that
    readline (which inserts their common prefix) leaves the typed word as it is.
    """
    result = completion.complete(line, endidx, cwd, env)
    if result is None:
        return []
    typed = line[begidx:endidx]
    if result.matches:
        base = os.path.commonprefix([m.rstrip("/") for m in result.matches])
        return [typed + m[len(base) :] for m in result.matches]
    if result.line[:begidx] != line[:begidx] or result.cursor < endidx:
        return []
    return [result.line[begidx : result.cursor]]


class Reader(Protocol):
    """Where lines come from: stdlib readline on a terminal, a script in tests."""

    def read(self, prompt: str, prefill: str = "") -> str:
        """One command line. Raises EOFError (Ctrl+D) or KeyboardInterrupt (Ctrl+C)."""

    def ask(self, prompt: str) -> str:
        """A short answer (y/N, a number, a path): never kept in history."""

    def set_history(self, entries: Sequence[str]) -> None: ...

    def add_history(self, line: str) -> None: ...


class ReadlineReader:
    """input() with GNU readline: editing, Up/Down, Ctrl+R, Tab. History is managed by us."""

    def __init__(self, completer: Callable[[str, int, int], list[str]] | None = None):
        import readline  # lazy: only the interactive CLI needs it

        self._rl = readline
        self._completer = completer
        self._candidates: list[str] = []
        readline.set_auto_history(False)  # y/N answers and chooser numbers stay out
        readline.set_completer_delims(_WORD_BREAKS)
        readline.set_completer(self._complete)
        readline.parse_and_bind("tab: complete")

    def _complete(self, text: str, state: int) -> str | None:
        if state == 0:
            self._candidates = []
            if self._completer is not None:
                rl = self._rl
                try:
                    self._candidates = self._completer(
                        rl.get_line_buffer(), rl.get_begidx(), rl.get_endidx()
                    )
                except Exception:  # noqa: BLE001 (a completion bug must not break the prompt)
                    log.exception("completion failed")
        return self._candidates[state] if state < len(self._candidates) else None

    def read(self, prompt: str, prefill: str = "") -> str:
        rl = self._rl
        if prefill:

            def hook() -> None:
                rl.insert_text(prefill)
                rl.redisplay()

            rl.set_pre_input_hook(hook)
        try:
            return input(prompt)
        finally:
            rl.set_pre_input_hook(None)

    def ask(self, prompt: str) -> str:
        completer, self._completer = self._completer, None  # no command completion here
        try:
            return input(prompt)
        finally:
            self._completer = completer

    def set_history(self, entries: Sequence[str]) -> None:
        self._rl.clear_history()
        for entry in entries:
            self._rl.add_history(entry)

    def add_history(self, line: str) -> None:
        self._rl.add_history(line)


class _InlineContext:
    """controller.JobContext for a job run on the calling thread."""

    def __init__(self, job: Job):
        self._job = job

    @property
    def cancelled(self) -> bool:
        return self._job.is_cancelled

    def emit(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        if self._job.on_output is not None:
            self._job.on_output(text, OutputKind(kind).value)

    def set_secret(self, reading: bool) -> None:
        if self._job.on_secret is not None:
            self._job.on_secret(reading)


# A CLI-only command (`fav`, `config`, `status`, …): handles the line, returns nothing.
CliCommand = Callable[["Cli", list[str], str], None]


class Cli:
    """The command-line front end (controller.FrontEnd)."""

    def __init__(
        self,
        config: AppConfig | None = None,
        reader: Reader | None = None,
        out: TextIO | None = None,
        stdin_fd: int | None = None,
        colour: bool | None = None,
        env: Mapping[str, str] | None = None,
    ):
        self.out = out if out is not None else sys.stdout
        self.env = os.environ if env is None else env
        # The terminal to pass typed keys from while a command runs (None: not a terminal).
        self.stdin_fd = stdin_fd
        out_tty = self._isatty(self.out)
        self.colour = (out_tty and not self.env.get("NO_COLOR")) if colour is None else colour
        self.tty_out = out_tty
        self.ctl = Controller(self, config)
        self.commands: dict[str, CliCommand] = {}  # CLI-only commands by first word
        self.single_words: dict[str, CliCommand] = {}  # …and those that are the whole line
        self.reader = reader if reader is not None else ReadlineReader(self._complete)
        self._recall: list[str] = []
        self._prefill = ""
        self._closing = False
        self._state = RunState.IDLE
        self._at_line_start = True
        self._tty_saved: list | None = None  # the terminal's settings while a command runs
        self._user_home = Path.home()
        cli_commands.install(self)  # fav, config, status, the CLI's own help

    @staticmethod
    def _isatty(stream: TextIO) -> bool:
        try:
            return stream.isatty()
        except (AttributeError, ValueError):
            return False

    @property
    def config(self) -> AppConfig:
        return self.ctl.config

    # --- the prompt loop -------------------------------------------------------------------

    def prompt(self) -> str:
        cfg = self.config
        stamp = f"[{datetime.now():%H:%M:%S}] " if cfg.ui.timestamps else ""
        text = f"{stamp}{PROMPT_NAME} {display_path(self.ctl.session.cwd, self._user_home)} $"
        if not self.colour:
            return text + " "
        # \x01…\x02 tell readline the colour codes take no room on the line.
        colour = _COLOURS[OutputKind.PROMPT]
        return f"\x01\x1b[{colour}m\x02{text}\x01{_RESET}\x02 "

    def run(self, announce: bool = False) -> int:
        self.ctl.start()
        if announce:
            self.show_line(NO_DISPLAY_NOTE, OutputKind.SYSTEM)
        self.show_line(
            f"somaari-terminal {__version__} — type a shell command, `help` or `about`. "
            "Ctrl+D or `exit` leaves.",
            OutputKind.SYSTEM,
        )
        try:
            while not self._closing:
                prefill, self._prefill = self._prefill, ""
                try:
                    line = self.reader.read(self.prompt(), prefill)
                except EOFError:  # Ctrl+D on an empty line
                    self._write("\n")
                    break
                except KeyboardInterrupt:  # Ctrl+C at the prompt: drop the line
                    self._write("\n")
                    continue
                self._at_line_start = True
                self.handle(line)
        finally:
            self.ctl.close()
        return 0

    def handle(self, line: str) -> None:
        """One submitted line: a CLI-only command, or a request for the controller."""
        if not line.strip():
            return
        if cli_commands.recall(self, line):  # !N: onto the line, and not into history
            return
        self._remember(line)
        command = self.local_command(line)
        if command is not None:
            self.ctl.expire_chooser()
            command(self, line.split()[1:], line)
            return
        self.ctl.submit(line)
        self._answer_choosers()

    def local_command(self, line: str) -> CliCommand | None:
        """The CLI-only command this line names, if any (`fav …`, `config …`, `status`)."""
        words = line.split()
        if len(words) == 1 and words[0] in self.single_words:
            return self.single_words[words[0]]
        return self.commands.get(words[0])

    def _remember(self, line: str) -> None:
        """Up/Down recall, like the GUI's input: no blank lines, no consecutive duplicates."""
        if self._recall and self._recall[-1] == line:
            return
        self._recall.append(line)
        del self._recall[: -max(self.config.history.max_commands, 1)]
        self.reader.add_history(line)
        self.ctl.note_recall(line)

    def _answer_choosers(self) -> None:
        """A chooser is open: ask for its number now (Enter cancels). One may lead to another."""
        while (count := self.ctl.choice_count) and not self._closing:
            answer = self.ask(f"Choose 1–{count} (Enter = cancel): ").strip()
            if answer.isdigit() and 1 <= int(answer) <= count:
                self.ctl.choose_number(int(answer))
            else:
                self.ctl.expire_chooser()
                self.show_line("cancelled — nothing was run", OutputKind.SYSTEM)

    def ask(self, prompt: str) -> str:
        """A short answer; Ctrl+C, Ctrl+D or no terminal count as an empty answer."""
        self.fresh_line()
        try:
            answer = self.reader.ask(prompt)
        except (EOFError, KeyboardInterrupt):
            self._write("\n")
            return ""
        self._at_line_start = True
        return answer

    def _complete(self, line: str, begidx: int, endidx: int) -> list[str]:
        session = self.ctl.session
        return complete_word(line, begidx, endidx, session.cwd, session.env)

    # --- front end: output -----------------------------------------------------------------

    def _write(self, text: str) -> None:
        if not text:
            return
        self.out.write(text)
        self.out.flush()
        self._at_line_start = text.endswith("\n")

    def _paint(self, text: str, kind: OutputKind) -> str:
        colour = _COLOURS.get(OutputKind(kind)) if self.colour else None
        return f"\x1b[{colour}m{text}{_RESET}" if colour and text else text

    def show_line(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        self.fresh_line()
        self._write(self._paint(text, kind) + "\n")

    def show_link(self, text: str, href: str) -> None:
        if href.startswith(f"{EDIT_SCHEME}:"):
            return  # here a declined proposal comes back on the line to edit instead
        self.show_line(text)

    def feed(self, text: str, kind: OutputKind) -> None:
        if kind == OutputKind.AI:
            self._write(self._paint(text, OutputKind.AI))
            return
        # A command's own output: the terminal renders its colours and progress lines itself.
        self._write(text if self.tty_out else text.replace("\r\n", "\n"))

    def end_stream(self) -> None:
        self.fresh_line()

    def fresh_line(self) -> None:
        if not self._at_line_start:
            self._write("\n")

    def clear_output(self) -> None:
        if self.tty_out:
            self._write("\x1b[H\x1b[2J\x1b[3J")
            self._at_line_start = True

    def columns_rows(self) -> tuple[int, int]:
        size = shutil.get_terminal_size((100, 30))
        return size.columns, size.lines

    # --- front end: input ------------------------------------------------------------------

    def set_input(self, text: str) -> None:
        self._prefill = text  # on the next prompt, ready to edit

    def recall_history(self) -> Sequence[str]:
        return self._recall

    def set_history(self, entries: list[str], recall: list[str] | None) -> None:
        if recall is None:
            return  # a command ran: it is already in our recall
        keep = max(self.config.history.max_commands, 1)
        self._recall = [e for e in recall if e.strip()][-keep:]
        self.reader.set_history(self._recall)

    def set_choice_count(self, count: int) -> None:
        pass  # asked for after the request, from ctl.choice_count

    def set_secret(self, reading: bool) -> None:
        pass  # the command's own terminal echoes what is typed, or doesn't (see _command_io)

    # --- front end: state ------------------------------------------------------------------

    def set_run_state(self, state: RunState) -> None:
        previous, self._state = self._state, state
        if previous is RunState.IDLE and state in (RunState.ROUTING, RunState.THINKING):
            self.show_line(THINKING, OutputKind.SYSTEM)  # once per request, no spinner

    def status_changed(self) -> None:
        pass  # shown on demand by `status`

    def cwd_changed(self, cwd: Path) -> None:
        pass  # the prompt is built from the session each time

    # --- front end: work -------------------------------------------------------------------

    def start_job(self, job: Job) -> None:
        """Run the job here and now. Ctrl+C while it waits on the AI abandons the lookup."""
        try:
            result = job.fn(_InlineContext(job))
        except KeyboardInterrupt:
            self.ctl.stop()
        except Exception as e:  # noqa: BLE001 (reported like the GUI worker does, not raised)
            log.exception("job %s failed", job.name)
            if job.on_failed is not None:
                job.on_failed(redact_text(str(e)) or type(e).__name__)
        else:
            if not job.is_cancelled and job.on_finished is not None:
                job.on_finished(result)
        finally:
            if job.on_done is not None:
                job.on_done()

    def run_background(
        self,
        fn: Callable[[], Any],
        name: str,
        on_result: Callable[[Any], None] | None = None,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Small writes and reads: done inline (no worker threads in the CLI)."""
        try:
            result = fn()
        except Exception:  # noqa: BLE001
            log.exception("job %s failed", name)
        else:
            if on_result is not None:
                on_result(result)
        finally:
            if on_done is not None:
                on_done()

    def start_command(self, command: str) -> None:
        with self._command_io():
            self.ctl.run_in_pty(command)

    @contextlib.contextmanager
    def _command_io(self) -> Iterator[None]:
        """While a command runs: typed lines go to it, Ctrl+C stops it, echo is restored after."""
        fd = self.stdin_fd
        intr_r, intr_w = os.pipe()
        wake_r, wake_w = os.pipe()
        os.set_blocking(intr_w, False)
        if fd is not None:
            # Keys go to the command as they are typed: its own terminal (the PTY) then does
            # the echo and line editing, so a password prompt hides what is typed by itself.
            # Signals stay with us (ISIG): Ctrl+C is a stop request, not a byte.
            try:
                self._tty_saved = termios.tcgetattr(fd)
                attrs = termios.tcgetattr(fd)
                attrs[3] &= ~(termios.ICANON | termios.ECHO)
                attrs[6][termios.VMIN], attrs[6][termios.VTIME] = 1, 0
                termios.tcsetattr(fd, termios.TCSADRAIN, attrs)
            except termios.error:
                fd, self._tty_saved = None, None
        old_handler = None
        in_main = threading.current_thread() is threading.main_thread()
        if in_main:
            # The handler only pokes the pipe: nothing here may take a lock.
            def on_sigint(signum: int, frame: object) -> None:
                with contextlib.suppress(OSError):
                    os.write(intr_w, b"x")

            old_handler = signal.signal(signal.SIGINT, on_sigint)
        pump = threading.Thread(
            target=self._pump, args=(fd, intr_r, wake_r), name="cli-input", daemon=True
        )
        pump.start()
        try:
            yield
        finally:
            os.write(wake_w, b"x")
            pump.join()
            if in_main:
                signal.signal(signal.SIGINT, old_handler)
            if self._tty_saved is not None and fd is not None:
                with contextlib.suppress(termios.error):
                    termios.tcsetattr(fd, termios.TCSADRAIN, self._tty_saved)
            self._tty_saved = None
            for pipe_fd in (intr_r, intr_w, wake_r, wake_w):
                os.close(pipe_fd)

    def _pump(self, fd: int | None, intr_r: int, wake_r: int) -> None:
        """The one helper thread, alive only while a command runs. Blocks in select()."""
        watched = [intr_r, wake_r] + ([fd] if fd is not None else [])
        while True:
            try:
                ready, _, _ = select.select(watched, [], [])
            except (OSError, ValueError):
                return
            if wake_r in ready:
                return
            if intr_r in ready:
                os.read(intr_r, 64)
                self.ctl.stop()  # Ctrl+C: SIGINT → SIGTERM → SIGKILL to the command's group
            if fd is not None and fd in ready:
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    data = b""
                if not data:  # the terminal is gone (hang-up): stop watching it
                    watched.remove(fd)
                    fd = None
                    continue
                runner = self.ctl.runner
                if runner is not None:
                    runner.write_input(data)

    def hand_off(self, command: str, reason: str) -> str | None:
        """Full-screen programs, root shells, sudo (when configured): straight on this terminal."""
        if self.stdin_fd is None:
            what = "a root shell" if reason == PRIVILEGED_SHELL else f"`{reason}`"
            self.show_line(
                f"{what} needs an interactive terminal — not run (input is not a terminal)",
                OutputKind.STDERR,
            )
            return None
        term = self.config.terminal
        try:
            shell = resolve_shell(term.shell)
            code = self.run_on_tty([shell, "-c", command])
        except (ExecutorError, OSError) as e:
            self.show_line(str(e), OutputKind.STDERR)
            return None
        self._at_line_start = True
        self.show_line(f"[exit {code}]", OutputKind.SYSTEM)
        return "ran on the terminal"

    def run_on_tty(self, argv: list[str]) -> int:
        """Run with the terminal as its own; Ctrl+C goes to it, not to us. Blocks until it ends."""
        fd = self.stdin_fd
        saved = None
        if fd is not None:
            with contextlib.suppress(termios.error):
                saved = termios.tcgetattr(fd)
        in_main = threading.current_thread() is threading.main_thread()
        # A Python handler (not SIG_IGN): the child starts with the default action again.
        old = signal.signal(signal.SIGINT, lambda *_: None) if in_main else None
        try:
            session = self.ctl.session
            # argv list, no shell=True; the command passed security.validate() already.
            return subprocess.call(argv, cwd=session.cwd, env=session.env)  # noqa: S603
        finally:
            if in_main:
                signal.signal(signal.SIGINT, old)
            if saved is not None and fd is not None:
                with contextlib.suppress(termios.error):
                    termios.tcsetattr(fd, termios.TCSADRAIN, saved)

    def confirm(self, result: security.ValidationResult) -> None:
        """The reasons the dialog shows, then y/N. Default No; a blocked command never asks."""
        blocked = result.verdict is security.Verdict.BLOCK
        if blocked:
            for reason in result.reasons[1:]:  # the first is already on the "blocked:" line
                self.show_line(f"  • {reason}", OutputKind.STDERR)
            self.ctl.confirm_done(result, False)
            return
        self.show_line("This command needs your confirmation before it runs.", OutputKind.WARNING)
        self.show_line(f"{ORIGIN_LABELS[result.origin]}:")
        for part in visible_command(result.command).split("\n"):
            self.show_line(f"    {part}")
        self.show_line("Why:")
        for reason in result.reasons or ["(no reason)"]:
            self.show_line(f"  • {reason}")
        answer = self.ask(CONFIRM_PROMPT).strip().lower()
        self.ctl.confirm_done(result, answer in ("y", "yes"))

    def open_target(self, decision: RouteDecision) -> Opened:
        session = self.ctl.session
        if desktop_available(self.env):
            return open_on_desktop(decision, self.config, session.cwd, session.env, self.ctl.apps)
        return open_headless(decision, self.config, session.cwd)

    def pick_file(self) -> None:
        path = self.ask("File to open (Enter = cancel): ").strip()
        if path:
            self.ctl.open_file(os.path.expanduser(path))
        else:
            self.show_line("cancelled — nothing was opened", OutputKind.SYSTEM)

    def copy_text(self, text: str) -> None:
        if desktop_available(self.env) and openers.copy_to_clipboard(text, self.env):
            return
        sequence = openers.osc52(text) if self.tty_out else None
        if sequence is None:
            self.show_line(
                "no clipboard here — run `about` and copy the text by hand", OutputKind.WARNING
            )
            return
        self.out.write(sequence)
        self.out.flush()
        self.show_line(OSC52_NOTE, OutputKind.SYSTEM)

    def close(self) -> None:
        self._closing = True


def run_cli(announce: bool = False) -> int:
    """`somaari-terminal --cli`, or the bare command when there is no display."""
    from somaari_terminal import app, profiling

    try:
        cfg = app.prepare()
    except ConfigError as e:
        print(f"somaari-terminal: {e}", file=sys.stderr)
        return 2
    stdin_fd = None
    with contextlib.suppress(AttributeError, ValueError, OSError):
        if sys.stdin.isatty():
            stdin_fd = sys.stdin.fileno()
    cli = Cli(cfg, stdin_fd=stdin_fd)
    profiling.phase("cli ready")
    return cli.run(announce=announce)
