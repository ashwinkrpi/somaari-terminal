"""Conversation turns and command recall, redacted before they are kept.

A Turn is one submitted line: the input (redacted), how it was routed, and a short result
summary — exit code, the first/last few output lines, files a command listed and files that
were opened. Turns live in an in-memory ring buffer (history.max_turns) that context.py reads
for AI requests; with history.persist they are also appended to
~/.local/share/somaari-ai/history/turns.jsonl. Full output is never kept.

Command recall (Up/Down) is saved separately, one redacted line per command, like
bash_history (history.save_commands). No GUI imports; file writes are small appends.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from somaari_ai.redact import redact_text

log = logging.getLogger(__name__)

TURNS_FILE = "turns.jsonl"
COMMANDS_FILE = "commands"
MAX_LINE_CHARS = 200  # one kept output line
MAX_INPUT_CHARS = 2000  # one kept input / command
MAX_TURNS_FILE_BYTES = 1_000_000  # turns.jsonl is rotated to turns.jsonl.1 beyond this

# Listed-file extraction: bounded work per command.
MAX_SCAN_LINES = 300
MAX_LISTED_FILES = 40
MAX_NAME_CHARS = 255
_TRIM = "'\"`,;:()[]{}<>"
_LS_MARKS = "*/=@|"  # ls -F / -p suffixes


class ResultSummary(BaseModel):
    """What a turn produced. Output lines are redacted and capped when built."""

    model_config = ConfigDict(extra="forbid")

    exit_code: int | None = None
    head: list[str] = Field(default_factory=list)  # first output lines
    tail: list[str] = Field(default_factory=list)  # last output lines (after head)
    lines: int = 0  # total output lines seen
    listed: list[str] = Field(default_factory=list)  # absolute paths the output named
    opened: list[str] = Field(default_factory=list)  # absolute paths/URLs/apps opened
    note: str = ""  # e.g. "opened in xfce4-terminal", "blocked", "answered"


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time: float
    input: str  # redacted
    cwd: str  # where the turn started (absolute; local only — context.py sends a label)
    route: str = ""  # builtin / shell / url / file / … / ask_ai / unavailable
    source: str = ""  # user / detector / jev / generator
    command: str = ""  # the command that ran, if it differs from input (redacted)
    result: ResultSummary = Field(default_factory=ResultSummary)


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def new_turn(text: str, cwd: Path, now: float | None = None) -> Turn:
    return Turn(
        time=time.time() if now is None else now,
        input=clip(redact_text(text.strip()), MAX_INPUT_CHARS),
        cwd=str(cwd),
    )


# --- output summary ----------------------------------------------------------------------------


@dataclass
class OutputSummarizer:
    """Keeps the first/last `keep` lines of a command's output (ANSI removed), nothing more.

    Fed from the worker thread that runs the command; `summary()` is called there too, after
    the command ends, so the listed-file check (a few stats) never runs on the GUI thread.
    """

    keep: int = 3
    head: list[str] = field(default_factory=list)
    tail: deque[str] = field(default_factory=deque)
    scan: list[str] = field(default_factory=list)  # first MAX_SCAN_LINES lines, for listed files
    lines: int = 0
    _current: str = ""
    _parser: object = None

    def feed(self, chunk: str) -> None:
        from somaari_ai.ansi import AnsiParser, Text

        if self._parser is None:
            self._parser = AnsiParser()
        for token in self._parser.feed(chunk):  # type: ignore[attr-defined]
            if not isinstance(token, Text):
                self._current = ""  # a lone \r redraws the line
                continue
            parts = token.text.split("\n")
            self._current += parts[0]
            for part in parts[1:]:
                self._line(self._current)
                self._current = part

    def _line(self, line: str) -> None:
        line = line.rstrip()
        self.lines += 1
        if len(self.scan) < MAX_SCAN_LINES:
            self.scan.append(line[:1000])
        line = clip(line, MAX_LINE_CHARS)
        if len(self.head) < self.keep:
            self.head.append(line)
            return
        self.tail.append(line)
        if len(self.tail) > self.keep:
            self.tail.popleft()

    def summary(self, exit_code: int | None, cwd: Path) -> ResultSummary:
        if self._current.strip():
            self._line(self._current)
            self._current = ""
        return ResultSummary(
            exit_code=exit_code,
            head=[redact_text(x) for x in self.head],
            tail=[redact_text(x) for x in self.tail],
            lines=self.lines,
            listed=listed_files(self.scan, cwd),
        )


def listed_files(lines: Iterable[str], cwd: Path, limit: int = MAX_LISTED_FILES) -> list[str]:
    """Absolute paths of existing files/folders named in output lines (`ls`, `find`, `grep -l`).

    Whitespace-separated words only (names with spaces are missed); `ls -F` marks and quotes
    are trimmed. Blocking (stat per word): call off the GUI thread.
    """
    found: list[str] = []
    seen: set[str] = set()
    for line in lines:
        for word in line.split():
            name = word.strip(_TRIM).rstrip(_LS_MARKS)
            if name.startswith("./"):
                name = name[2:]
            if not name or name in (".", "..") or len(name) > MAX_NAME_CHARS or "\x00" in name:
                continue
            if name.startswith("~/"):
                name = str(Path.home() / name[2:])
            path = Path(os.path.normpath(cwd / name))
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            try:
                if not os.path.lexists(path):
                    continue
            except (OSError, ValueError):
                continue
            found.append(key)
            if len(found) >= limit:
                return found
    return found


# --- turns -------------------------------------------------------------------------------------


class TurnHistory:
    """Ring buffer of recent turns; the newest may still be filled in until the next begins.

    GUI-thread only for begin/current/recent. Persisting happens when a turn is finished
    (the next one begins, or the window closes): one JSON line, already redacted.
    """

    def __init__(self, max_turns: int = 50, directory: Path | None = None):
        self._turns: deque[Turn] = deque(maxlen=max_turns)
        self._directory = directory  # None = in memory only
        self._open: Turn | None = None
        self._lock = threading.Lock()

    def begin(self, text: str, cwd: Path, now: float | None = None) -> Turn:
        self.finish()
        turn = new_turn(text, cwd, now)
        self._turns.append(turn)
        self._open = turn
        return turn

    @property
    def current(self) -> Turn | None:
        """The turn still being filled in (None after finish())."""
        return self._open

    def finish(self) -> Turn | None:
        """Close the open turn and return it (for persist()); None if none was open."""
        turn, self._open = self._open, None
        return turn

    def recent(self, n: int, include_current: bool = False) -> list[Turn]:
        """The last n turns, oldest first (copies: safe to hand to a worker).

        The open turn (the request being handled now) is left out unless include_current.
        """
        turns = list(self._turns)
        if not include_current and self._open is not None and turns and turns[-1] is self._open:
            turns.pop()
        if n <= 0:
            return []
        return [t.model_copy(deep=True) for t in turns[-n:]]

    def __len__(self) -> int:
        return len(self._turns)

    def persist(self, turn: Turn) -> None:
        """Append one turn to turns.jsonl. Small blocking write; errors are logged, not raised."""
        if self._directory is None:
            return
        line = json.dumps(turn.model_dump(), ensure_ascii=False) + "\n"
        path = self._directory / TURNS_FILE
        with self._lock:
            try:
                private_dir(self._directory)
                if path.exists() and path.stat().st_size > MAX_TURNS_FILE_BYTES:
                    path.replace(path.with_name(TURNS_FILE + ".1"))
                _append(path, line)
            except OSError as e:
                log.warning("could not save history: %s", e.strerror or e)


def load_turns(directory: Path, limit: int) -> list[Turn]:
    """The last `limit` saved turns (for tools and tests; the app starts each session empty)."""
    path = directory / TURNS_FILE
    try:
        raw = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    turns = []
    for line in raw[-limit:]:
        try:
            turns.append(Turn.model_validate_json(line))
        except ValueError:
            continue
    return turns


# --- command recall ----------------------------------------------------------------------------


class CommandHistory:
    """Up/Down recall saved across sessions, redacted, capped at `max_entries` lines."""

    def __init__(self, path: Path | None, max_entries: int = 1000):
        self.path = path  # None = not saved
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._pending: deque[str] = deque()  # queued on the GUI thread, written by flush()

    def load(self) -> list[str]:
        if self.path is None:
            return []
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        lines = [x for x in lines if x.strip()]
        if len(lines) > self.max_entries:
            lines = lines[-self.max_entries :]
            self._rewrite(lines)
        return lines

    def append(self, command: str) -> None:
        """Save one command (redacted, one line). Blocking write: fine on the worker pool."""
        self.queue(command)
        self.flush()

    def queue(self, command: str) -> None:
        """Non-blocking (GUI thread): remember a command for the next flush(), in typing order."""
        if self.path is not None and command.strip():
            self._pending.append(command)

    def flush(self) -> None:
        """Write every queued command, oldest first. Blocking: run it on the worker pool.

        Each command queues before its flush job starts, and the lock makes one job drain the
        queue at a time, so the file keeps typing order even when two jobs run at once.
        """
        if self.path is None:
            return
        with self._lock:
            while self._pending:
                command = self._pending.popleft()
                line = clip(redact_text(" ".join(command.split("\n")).strip()), MAX_INPUT_CHARS)
                try:
                    private_dir(self.path.parent)
                    _append(self.path, line + "\n")
                except OSError as e:
                    log.warning("could not save command history: %s", e.strerror or e)

    def _rewrite(self, lines: list[str]) -> None:
        if self.path is None:
            return
        with self._lock:
            try:
                tmp = self.path.with_name(self.path.name + ".tmp")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write("".join(x + "\n" for x in lines))
                tmp.replace(self.path)
            except OSError as e:
                log.warning("could not trim command history: %s", e.strerror or e)


def private_dir(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)


def _append(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(text)
