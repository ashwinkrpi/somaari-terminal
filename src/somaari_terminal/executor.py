"""Run shell commands in a PTY and hand full-screen programs off to a real terminal. Linux-only.

Every command, typed or AI-generated, passes security.validate() (and a confirmation when
the verdict asks for one) before it reaches this module. Commands run as `<shell> -c <command>`
in their own session and process group so Stop can signal everything they started. The stdout
PTY is the command's controlling terminal, so sudo can ask for its password there and the user
can type into a running command (CommandRunner.write_input).
"""

from __future__ import annotations

import codecs
import contextlib
import errno
import fcntl
import logging
import os
import selectors
import shlex
import shutil
import signal
import struct
import subprocess
import termios
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from somaari_terminal import openers
from somaari_terminal.security import PRIVILEGE_WRAPPERS, WRAPPER_VALUE_OPTS
from somaari_terminal.security import _skip_options as skip_wrapper_options

log = logging.getLogger(__name__)

READ_SIZE = 65536
FLUSH_INTERVAL_S = 0.03  # coalesce output so a chatty command can't flood the GUI thread
FLUSH_BYTES = 65536
DRAIN_TIMEOUT_S = 0.2  # after the shell exits, how long to wait for the last output
SECRET_RECHECK_S = 0.2  # while a password is being read: notice echo coming back without output


class Stream(StrEnum):
    STDOUT = "stdout"
    STDERR = "stderr"


class ExecutorError(Exception):
    """The command could not be started (shell missing, bad cwd, …)."""


@dataclass(frozen=True)
class ExecResult:
    returncode: int  # shell convention: 128 + signal number when killed by a signal
    signal_name: str | None  # e.g. "SIGINT" when killed by a signal
    duration_s: float
    stopped: bool  # the user pressed Stop

    def footer(self) -> str:
        parts = ["stopped"] if self.stopped else []
        parts.append(f"exit {self.returncode}")
        if self.signal_name:
            parts.append(self.signal_name)
        parts.append(f"{self.duration_s:.2f}s")
        return "[" + " · ".join(parts) + "]"


def resolve_shell(shell: str) -> str:
    path = shell if os.path.isabs(shell) else shutil.which(shell)
    if not path or not os.access(path, os.X_OK):
        raise ExecutorError(f"shell not found: {shell} (set terminal.shell in config)")
    return path


def _prepare_slave(fd: int, columns: int, rows: int) -> None:
    attrs = termios.tcgetattr(fd)
    attrs[1] &= ~termios.ONLCR  # oflag: keep \n as \n
    # lflag: cooked mode, like a real terminal: typed lines echo, Ctrl+D (\x04) is end of input.
    attrs[3] |= termios.ECHO | termios.ICANON
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))


def _prepare_child() -> None:
    """In the child, after setsid: reset SIGHUP and make stdin (the stdout PTY) controlling.

    Python's restore_signals=True leaves SIGHUP alone, so launching the app with SIGHUP ignored
    (e.g. nohup) would stop the exit SIGHUP from ending leftover background jobs.
    sudo/su/doas read passwords from /dev/tty; without TIOCSCTTY sudo fails ("a terminal is
    required"). Runs between fork and exec, touching no Python locks.
    """
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def _reading_secret(fd: int) -> bool:
    """Echo off but line editing on: someone is reading a password (sudo, su, passwd, read -s).

    Raw mode (echo and line editing both off, e.g. sudo relaying to its own PTY) is not.
    On Linux, tcgetattr on the master reports the slave's settings.
    """
    try:
        lflag = termios.tcgetattr(fd)[3]
    except termios.error:
        return False
    return not lflag & termios.ECHO and bool(lflag & termios.ICANON)


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_group(pgid: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, sig)


OutputFn = Callable[[str, Stream], None]
SecretFn = Callable[[bool], None]


class CommandRunner:
    """One foreground command. run() blocks (call it off the GUI thread); stop() is thread-safe."""

    def __init__(
        self,
        command: str,
        cwd: Path,
        env: Mapping[str, str],
        shell: str = "/bin/bash",
        stop_grace_s: float = 2.0,
        columns: int = 100,
        rows: int = 30,
    ):
        self.command = command
        self.cwd = cwd
        self.env = dict(env)
        self.shell = shell
        self.stop_grace_s = stop_grace_s
        self.columns = max(columns, 20)
        self.rows = max(rows, 5)
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_w, False)
        self._stop_requested = threading.Event()
        self._lock = threading.Lock()  # guards the wake pipe and PTY master against use after close
        self._closed = False
        self._pty_done = False  # the PTY is closed again: late input is refused
        self._input_fd: int | None = None  # the stdout PTY master while the command runs
        self._early_input = bytearray()  # typed before the PTY existed (the run is just starting)

    def stop(self) -> None:
        with self._lock:
            if self._stop_requested.is_set() or self._closed:
                self._stop_requested.set()
                return
            self._stop_requested.set()
            os.write(self._wake_w, b"x")

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested.is_set()

    def write_input(self, data: bytes) -> bool:
        """Type `data` into the running command's terminal (thread-safe, never blocks).

        Input typed just before the command starts is kept and delivered when it does. False once
        the command has finished, or when the terminal's input buffer is full.
        """
        with self._lock:
            if self._closed or (self._input_fd is None and self._pty_done):
                return False
            if self._input_fd is None:
                self._early_input += data
                return True
            try:
                return os.write(self._input_fd, data) == len(data)
            except OSError as e:
                log.info("input not delivered: %s", e.strerror)
                return False

    def run(self, on_output: OutputFn, on_secret: SecretFn | None = None) -> ExecResult:
        """Run to the end. `on_secret(True/False)` reports when a password prompt starts/ends."""
        try:
            return self._run(on_output, on_secret)
        finally:
            with self._lock:
                self._closed = True
                os.close(self._wake_r)
                os.close(self._wake_w)

    def _run(self, on_output: OutputFn, on_secret: SecretFn | None) -> ExecResult:
        shell = resolve_shell(self.shell)
        if not self.cwd.is_dir():
            raise ExecutorError(f"working directory does not exist: {self.cwd}")
        out_master, out_slave = os.openpty()
        err_master, err_slave = os.openpty()
        masters = {out_master: Stream.STDOUT, err_master: Stream.STDERR}
        try:
            for fd in (out_slave, err_slave):
                _prepare_slave(fd, self.columns, self.rows)
            start = time.monotonic()
            try:
                # argv list, no shell=True: the shell itself is the program we run.
                proc = subprocess.Popen(  # noqa: S603
                    [shell, "-c", self.command],
                    stdin=out_slave,
                    stdout=out_slave,
                    stderr=err_slave,
                    cwd=self.cwd,
                    env=self.env,
                    start_new_session=True,
                    close_fds=True,
                    preexec_fn=_prepare_child,  # noqa: PLW1509 (one signal reset + ioctl, no locks)
                )
            except OSError as e:
                raise ExecutorError(f"cannot start {shell}: {e.strerror}") from e
            finally:
                os.close(out_slave)
                os.close(err_slave)
            log.info("started pid %s: %s", proc.pid, self.command)
            os.set_blocking(out_master, False)  # write_input must never block the GUI thread
            with self._lock:
                self._input_fd = out_master
                if self._early_input:
                    with contextlib.suppress(OSError):
                        os.write(out_master, self._early_input)
                    self._early_input.clear()
            returncode = self._loop(proc, masters, on_output, on_secret)
            duration = time.monotonic() - start
        finally:
            with self._lock:
                self._input_fd = None
                self._pty_done = True
            for fd in masters:
                with contextlib.suppress(OSError):
                    os.close(fd)

        signal_name = None
        if returncode < 0:
            with contextlib.suppress(ValueError):
                signal_name = signal.Signals(-returncode).name
            returncode = 128 - returncode
        log.info("pid %s ended: exit %s in %.2fs", proc.pid, returncode, duration)
        return ExecResult(returncode, signal_name, duration, self.stop_requested)

    def _loop(
        self,
        proc: subprocess.Popen,
        masters: dict[int, Stream],
        on_output: OutputFn,
        on_secret: SecretFn | None,
    ) -> int:
        pgid = proc.pid  # start_new_session: the shell leads its own group
        tty_fd = next(fd for fd, s in masters.items() if s is Stream.STDOUT)
        secret = False
        decoders = {
            s: codecs.getincrementaldecoder("utf-8")(errors="replace") for s in masters.values()
        }
        pending: list[tuple[Stream, str]] = []
        pending_bytes = 0
        flush_at: float | None = None

        def flush() -> None:
            nonlocal pending_bytes, flush_at
            # Merge consecutive chunks of the same stream; order between streams is kept.
            merged: list[tuple[Stream, str]] = []
            for stream, text in pending:
                if merged and merged[-1][0] is stream:
                    merged[-1] = (stream, merged[-1][1] + text)
                else:
                    merged.append((stream, text))
            pending.clear()
            pending_bytes, flush_at = 0, None
            for stream, text in merged:
                if text:
                    on_output(text, stream)
            check_secret()

        def check_secret() -> None:
            # After output, not on a timer: password readers turn echo off before the prompt.
            nonlocal secret
            if on_secret is not None and _reading_secret(tty_fd) != secret:
                secret = not secret
                on_secret(secret)

        sel = selectors.DefaultSelector()
        pidfd = os.pidfd_open(proc.pid)
        try:
            for fd in masters:
                sel.register(fd, selectors.EVENT_READ, "out")
            sel.register(pidfd, selectors.EVENT_READ, "exit")
            sel.register(self._wake_r, selectors.EVENT_READ, "stop")

            escalation: list[tuple[float, signal.Signals]] = []
            exited_at: float | None = None
            open_masters = set(masters)

            while True:
                now = time.monotonic()
                deadlines = [flush_at] if flush_at is not None else []
                if escalation:
                    deadlines.append(escalation[0][0])
                if exited_at is not None:
                    deadlines.append(exited_at + DRAIN_TIMEOUT_S)
                if secret:  # `sudo true` prints nothing after the password: still notice it
                    deadlines.append(now + SECRET_RECHECK_S)
                timeout = max(0.0, min(deadlines) - now) if deadlines else None

                for key, _ in sel.select(timeout):
                    if key.data == "out":
                        fd = key.fd
                        try:
                            data = os.read(fd, READ_SIZE)
                        except BlockingIOError:  # master is non-blocking (for write_input)
                            continue
                        except OSError as e:
                            if e.errno != errno.EIO:
                                raise
                            data = b""
                        if not data:  # every writer closed the slave
                            sel.unregister(fd)
                            open_masters.discard(fd)
                            continue
                        stream = masters[fd]
                        pending.append((stream, decoders[stream].decode(data)))
                        pending_bytes += len(data)
                        if flush_at is None:
                            flush_at = time.monotonic() + FLUSH_INTERVAL_S
                    elif key.data == "exit":
                        sel.unregister(pidfd)
                        proc.wait()
                        exited_at = time.monotonic()
                    elif key.data == "stop":
                        sel.unregister(self._wake_r)
                        log.info("stop pid %s: SIGINT to group", proc.pid)
                        _signal_group(pgid, signal.SIGINT)
                        now = time.monotonic()
                        escalation = [
                            (now + self.stop_grace_s, signal.SIGTERM),
                            (now + 2 * self.stop_grace_s, signal.SIGKILL),
                        ]

                now = time.monotonic()
                if pending and (pending_bytes >= FLUSH_BYTES or (flush_at and now >= flush_at)):
                    flush()
                elif secret and exited_at is None:
                    check_secret()
                while escalation and now >= escalation[0][0]:
                    _, sig = escalation.pop(0)
                    if _group_alive(pgid):
                        log.info("stop pid %s: %s to group", proc.pid, sig.name)
                        _signal_group(pgid, sig)
                if exited_at is not None:
                    drained = not open_masters or now >= exited_at + DRAIN_TIMEOUT_S
                    group_done = not escalation or not _group_alive(pgid)
                    if drained and group_done:
                        break

            # Leftover background members of the group: hang up, like closing a terminal.
            if _group_alive(pgid):
                _signal_group(pgid, signal.SIGHUP)
        finally:
            sel.close()
            os.close(pidfd)
            if proc.returncode is None:  # unexpected error: don't leave the command running
                _signal_group(pgid, signal.SIGKILL)
                proc.wait()

        for stream, decoder in decoders.items():
            tail = decoder.decode(b"", final=True)
            if tail:
                pending.append((stream, tail))
        flush()
        return proc.returncode


# --- handoff to a real terminal ------------------------------------------------------------

_SEGMENT_OPERATORS = frozenset({"|", "||", "&", "&&", ";", ";;", "|&", "(", ")"})
_ASSIGNMENT_PREFIX = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_")


def _segments(command: str) -> list[list[str]]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    segments: list[list[str]] = [[]]
    try:
        for token in lexer:
            if token in _SEGMENT_OPERATORS:
                segments.append([])
            else:
                segments[-1].append(token)
    except ValueError:  # unbalanced quotes: fall back to plain splitting
        return [command.split()]
    return [s for s in segments if s]


def _is_assignment(word: str) -> bool:
    name, sep, _ = word.partition("=")
    return bool(sep) and bool(name) and name[0] in _ASSIGNMENT_PREFIX and name.isidentifier()


# Root shells we can't host: what's typed into them would skip the policy check.
ROOT_SHELL_OPTS = frozenset({"-i", "-s", "--login", "--shell"})
PRIVILEGED_SHELL = "root shell"


def _privileged_shell(wrapper: str, opts: list[str], rest: list[str]) -> bool:
    if rest:
        return False
    if wrapper == "pkexec":
        return True  # bare pkexec starts a root shell
    letters = {c for o in opts if o.startswith("-") and not o.startswith("--") for c in o[1:]}
    return bool(set(opts) & ROOT_SHELL_OPTS or {"i", "s"} & letters)


def handoff_reason(
    command: str, programs: Sequence[str], bare_programs: Sequence[str] = ()
) -> str | None:
    """The program that needs a real terminal, scanning every pipeline segment.

    sudo/doas/pkexec are looked through (`sudo -u root vim` → "vim"); they run here, with the
    password typed into the window. An interactive root shell (`sudo -i`, `su`) → PRIVILEGED_SHELL.
    """
    for words in _segments(command):
        while words:
            while words and _is_assignment(words[0]):
                words = words[1:]
            if not words or os.path.basename(words[0]) not in PRIVILEGE_WRAPPERS:
                break
            wrapper = os.path.basename(words[0])
            rest, opts, _ = skip_wrapper_options(list(words[1:]), WRAPPER_VALUE_OPTS[wrapper])
            if _privileged_shell(wrapper, opts, [w for w in rest if w is not None]):
                return PRIVILEGED_SHELL
            words = [w for w in rest if w is not None]
        if not words:
            continue
        program = os.path.basename(words[0])
        if program == "su" and not {"-c", "--command"} & set(words[1:]):
            return PRIVILEGED_SHELL
        if program in programs:
            return program
        if program in bare_programs and len(words) == 1:
            return program
    return None


def terminal_argv(terminal: str, shell: str, command: str, cwd: Path, hold: bool) -> list[str]:
    name = os.path.basename(terminal)
    if name == "xfce4-terminal":
        argv = [terminal, "--working-directory", str(cwd)]
        if hold:
            argv.append("--hold")
        return [*argv, "-x", shell, "-c", command]
    # Most other terminals (xterm, lxterminal, x-terminal-emulator) take -e <argv…>; cwd via Popen.
    if hold:
        command = f'{command}; echo; read -r -p "[press Enter to close]" _'
    return [terminal, "-e", shell, "-c", command]


def launch_in_terminal(
    command: str,
    cwd: Path,
    env: Mapping[str, str],
    terminal: str,
    shell: str,
    hold: bool = False,
) -> None:
    """Open `command` in a separate terminal window. Raises ExecutorError if it can't start."""
    term_path = shutil.which(terminal)
    if not term_path:
        raise ExecutorError(
            f"terminal not found: {terminal} (install it or set terminal.handoff_terminal)"
        )
    argv = terminal_argv(term_path, resolve_shell(shell), command, cwd, hold)
    try:
        openers.spawn_detached(argv, cwd, env)
    except openers.OpenerError as e:
        raise ExecutorError(str(e)) from e
    log.info("handed off to %s: %s", terminal, command)
