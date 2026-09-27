"""Run shell commands in a PTY and hand interactive programs off to a real terminal. Linux-only.

Only commands the user typed reach this module in Stage 3; from Stage 5 every command passes
security.validate() first. Commands run as `<shell> -c <command>` in their own session and
process group so Stop can signal everything they started.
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

log = logging.getLogger(__name__)

READ_SIZE = 65536
FLUSH_INTERVAL_S = 0.03  # coalesce output so a chatty command can't flood the GUI thread
FLUSH_BYTES = 65536
DRAIN_TIMEOUT_S = 0.2  # after the shell exits, how long to wait for the last output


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
    attrs[3] &= ~(termios.ECHO | termios.ICANON)  # lflag: we never type into it
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))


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
        self._lock = threading.Lock()  # guards the wake pipe against use after close
        self._closed = False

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

    def run(self, on_output: OutputFn) -> ExecResult:
        try:
            return self._run(on_output)
        finally:
            with self._lock:
                self._closed = True
                os.close(self._wake_r)
                os.close(self._wake_w)

    def _run(self, on_output: OutputFn) -> ExecResult:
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
                )
            except OSError as e:
                raise ExecutorError(f"cannot start {shell}: {e.strerror}") from e
            finally:
                os.close(out_slave)
                os.close(err_slave)
            log.info("started pid %s: %s", proc.pid, self.command)
            returncode = self._loop(proc, masters, on_output)
            duration = time.monotonic() - start
        finally:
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

    def _loop(self, proc: subprocess.Popen, masters: dict[int, Stream], on_output: OutputFn) -> int:
        pgid = proc.pid  # start_new_session: the shell leads its own group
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
                timeout = max(0.0, min(deadlines) - now) if deadlines else None

                for key, _ in sel.select(timeout):
                    if key.data == "out":
                        fd = key.fd
                        try:
                            data = os.read(fd, READ_SIZE)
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


def handoff_reason(
    command: str, programs: Sequence[str], bare_programs: Sequence[str] = ()
) -> str | None:
    """The program that needs a real terminal (or "sudo"), scanning every pipeline segment."""
    for words in _segments(command):
        while words and _is_assignment(words[0]):
            words = words[1:]
        if not words:
            continue
        program = os.path.basename(words[0])
        if program == "sudo":
            return "sudo"
        if program in programs:
            return program
        if program in bare_programs and len(words) == 1:
            return program
    return None


_launched: list[subprocess.Popen] = []


def _reap_launched() -> None:
    _launched[:] = [p for p in _launched if p.poll() is None]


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
    _reap_launched()
    term_path = shutil.which(terminal)
    if not term_path:
        raise ExecutorError(
            f"terminal not found: {terminal} (install it or set terminal.handoff_terminal)"
        )
    argv = terminal_argv(term_path, resolve_shell(shell), command, cwd, hold)
    try:
        # argv list, no shell=True; the command is user-typed text run by their own shell.
        proc = subprocess.Popen(  # noqa: S603
            argv,
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        raise ExecutorError(f"cannot start {terminal}: {e.strerror}") from e
    _launched.append(proc)
    log.info("handed off to %s: %s", terminal, command)
