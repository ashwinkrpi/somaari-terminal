"""The user's own shell history file: found from the login shell, read and appended in its format.

The History panel and Up/Down recall show what this file holds, so a line deleted from
~/.zsh_history is gone from somaari-terminal too. Commands somaari-terminal runs are appended in the
shell's own format (history.save_commands), redacted, one line each; like HIST_IGNORE_SPACE /
HISTCONTROL=ignorespace, a command typed with a leading space is not written.

Where the file is: history.shell_history_file if set, else $HISTFILE, else the last
`HISTFILE=` in the shell's rc files, else the shell's default. Formats: zsh (plain or
EXTENDED_HISTORY, metafied bytes), bash (optional `#<time>` lines), fish (`- cmd:`), tcsh
(`#+<time>` lines), ksh/mksh (binary: read best-effort, never written). No GUI imports;
reads and writes block, so run them on the worker pool.
"""

from __future__ import annotations

import logging
import os
import pwd
import re
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from somaari_terminal.history import MAX_INPUT_CHARS, clip
from somaari_terminal.redact import redact_text

log = logging.getLogger(__name__)

MAX_READ_BYTES = 4_000_000  # only the file's tail is read: recall needs the newest lines


class Format(StrEnum):
    ZSH = "zsh"
    BASH = "bash"  # also sh/dash and unknown shells: one command per line
    FISH = "fish"
    CSH = "csh"
    KSH = "ksh"  # ksh93 / mksh binary files: read-only


SHELL_FORMATS: dict[str, Format] = {
    "zsh": Format.ZSH,
    "bash": Format.BASH,
    "sh": Format.BASH,
    "dash": Format.BASH,
    "fish": Format.FISH,
    "tcsh": Format.CSH,
    "csh": Format.CSH,
    "ksh": Format.KSH,
    "ksh93": Format.KSH,
    "mksh": Format.KSH,
}


@dataclass(frozen=True)
class HistoryFile:
    path: Path
    shell: str  # login shell name, e.g. "zsh"
    format: Format

    @property
    def writable(self) -> bool:
        return self.format is not Format.KSH


def login_shell(env: Mapping[str, str]) -> str:
    """The user's shell name: the passwd entry (what chsh set), else $SHELL, else bash."""
    try:
        shell = pwd.getpwuid(os.getuid()).pw_shell
    except (KeyError, OSError):
        shell = ""
    return Path(shell or env.get("SHELL", "") or "bash").name


# --- locating the file -------------------------------------------------------------------------

_RC_FILES: dict[str, tuple[str, ...]] = {
    "zsh": (".zshenv", ".zprofile", ".zshrc"),
    "bash": (".profile", ".bash_profile", ".bashrc"),
    "sh": (".profile",),
    "dash": (".profile",),
    "ksh": (".profile", ".kshrc"),
    "ksh93": (".profile", ".kshrc"),
    "mksh": (".profile", ".mkshrc"),
    "tcsh": (".cshrc", ".tcshrc"),
    "csh": (".cshrc",),
}

# HISTFILE=… (sh family) or `set histfile = …` (csh); the last one in the last file wins.
_SH_HISTFILE = re.compile(
    r"""^\s*(?:export\s+|typeset\s+(?:-x\s+)?)?HISTFILE=(["']?)([^"'\s;#]+)\1"""
)
_CSH_HISTFILE = re.compile(r"""^\s*set\s+histfile\s*=\s*(["']?)([^"'\s;#]+)\1""")
_VAR = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}|\$(\w+)")


def _expand(value: str, env: Mapping[str, str], home: Path) -> Path | None:
    """~, $VAR, ${VAR} and ${VAR:-default}; None when a variable is unknown or it is relative."""
    names = {**env, "HOME": str(home)}
    missing = False

    def sub(m: re.Match[str]) -> str:
        nonlocal missing
        name = m.group(1) or m.group(3)
        if names.get(name):
            return names[name]
        if m.group(2) is not None:
            return _VAR.sub(sub, m.group(2))
        missing = True
        return ""

    if value == "~" or value.startswith("~/"):
        value = str(home) + value[1:]
    value = _VAR.sub(sub, value)
    if missing or not value.startswith("/"):
        return None
    return Path(os.path.normpath(value))


def _rc_histfile(shell: str, env: Mapping[str, str], home: Path) -> Path | None:
    base = home
    if shell == "zsh" and (zdot := _expand(env.get("ZDOTDIR", ""), env, home)):
        base = zdot
    pattern = _CSH_HISTFILE if shell in ("tcsh", "csh") else _SH_HISTFILE
    found: Path | None = None
    for name in _RC_FILES.get(shell, ()):
        try:
            lines = (base / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if (m := pattern.match(line)) and (path := _expand(m.group(2), env, home)):
                found = path
    return found


def _default_file(shell: str, env: Mapping[str, str], home: Path) -> Path | None:
    if shell == "zsh":
        base = _expand(env.get("ZDOTDIR", ""), env, home) or home
        options = [base / ".zsh_history", base / ".histfile", home / ".zhistory"]
        return next((p for p in options if p.exists()), options[0])
    if shell == "bash":
        return home / ".bash_history"
    if shell == "fish":
        data = _expand(env.get("XDG_DATA_HOME", ""), env, home) or home / ".local" / "share"
        return data / "fish" / "fish_history"
    if shell in ("tcsh", "csh"):
        return home / ".history"
    if shell == "mksh":
        return home / ".mksh_history"
    if shell in ("ksh", "ksh93"):
        return home / ".sh_history"
    # sh, dash and unknown shells keep no history of their own.
    options = [home / ".sh_history", home / ".bash_history"]
    return next((p for p in options if p.exists()), None)


def locate(
    override: str, env: Mapping[str, str], home: Path | None = None, login: str | None = None
) -> HistoryFile | None:
    """The history file the user's login shell (or `login`) keeps, or None when it keeps none."""
    home = home or Path.home()
    shell = login or login_shell(env)
    path = (
        (_expand(override, env, home) if override else None)
        or _expand(env.get("HISTFILE", ""), env, home)
        or _rc_histfile(shell, env, home)
        or _default_file(shell, env, home)
    )
    if path is None:
        return None
    fmt = _sniff(path) or SHELL_FORMATS.get(shell, Format.BASH)
    return HistoryFile(path, shell, fmt)


def _sniff(path: Path) -> Format | None:
    """The format the file is really in (an override may name another shell's file)."""
    try:
        with open(path, "rb") as f:
            head = f.read(512)
    except OSError:
        return None
    if head.startswith((b"\x81\x01", b"\xab\xcd")):
        return Format.KSH
    if head.startswith(b"- cmd: "):
        return Format.FISH
    if re.match(rb": \d+:\d+;", head):
        return Format.ZSH
    return None


# --- reading -----------------------------------------------------------------------------------

_ZSH_META = 0x83
_ZSH_EXTENDED = re.compile(r"^: \d+:\d+;")
_BASH_TIME = re.compile(r"^#\d{9,}$")
_CSH_TIME = re.compile(r"^#\+\d{9,}$")


def _read_tail(path: Path) -> bytes:
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(max(0, size - MAX_READ_BYTES))
        data = f.read()
    if size > MAX_READ_BYTES:  # drop the partial first line
        data = data[data.find(b"\n") + 1 :]
    return data


def _unmetafy(data: bytes) -> bytes:
    """zsh writes bytes 0x83–0xa2 (and NUL) as 0x83, byte ^ 0x20."""
    pos = data.find(_ZSH_META)
    if pos < 0:
        return data
    out = bytearray()
    start = 0
    n = len(data)
    while pos >= 0:
        out += data[start:pos]
        if pos + 1 < n:
            out.append(data[pos + 1] ^ 0x20)
            start = pos + 2
        else:
            out.append(0x20 ^ 0x20)
            start = pos + 1
            break
        pos = data.find(_ZSH_META, start)
    if start < n:
        out += data[start:]
    return bytes(out)


def _metafy(data: bytes) -> bytes:
    out = bytearray()
    for b in data:
        if b == 0 or 0x83 <= b <= 0xA2:
            out += bytes((_ZSH_META, b ^ 0x20))
        else:
            out.append(b)
    return bytes(out)


def _zsh_entries(text: str) -> list[str]:
    entries: list[str] = []
    parts: list[str] = []
    for line in text.split("\n"):
        if not parts and line.startswith(": "):
            line = _ZSH_EXTENDED.sub("", line)
        if line.endswith("\\"):  # a multi-line command continues on the next line
            parts.append(line[:-1])
            continue
        if parts:
            parts.append(line)
            entries.append(" ".join(p.strip() for p in parts if p.strip()))
            parts = []
        elif line.strip():
            entries.append(line.strip())
    return entries


def _fish_entries(text: str) -> list[str]:
    entries = []
    for line in text.split("\n"):
        if line.startswith("- cmd: "):
            raw = line[len("- cmd: ") :]  # fish escapes \\ and newlines (\n)
            entries.append(
                re.sub(r"\\(.)", lambda m: " " if m.group(1) == "n" else m.group(1), raw)
            )
    return entries


def _printable(record: bytes) -> str | None:
    text = record.decode("utf-8", errors="replace")
    return text if text.strip() and all(c.isprintable() or c == "\t" for c in text) else None


def _binary_entries(data: bytes) -> list[str]:
    """ksh93 (magic 81 01, newline/NUL records) or mksh (magic ab cd, records of ff +
    a 4-byte line number + text + NUL). Best-effort: unreadable records are skipped."""
    if data.startswith(b"\xab\xcd"):
        records, i = [], 2
        while (start := data.find(b"\xff", i)) != -1:
            end = data.find(b"\x00", start + 5)
            end = len(data) if end == -1 else end
            records.append(data[start + 5 : end])
            i = end + 1
    else:
        records = re.split(rb"[\x00\n]", data.removeprefix(b"\x81\x01"))
    return [t for r in records if (t := _printable(r)) is not None]


def parse(data: bytes, fmt: Format) -> list[str]:
    """Commands in the file, oldest first, one line each."""
    if fmt is Format.KSH:
        entries = _binary_entries(data)
    else:
        if fmt is Format.ZSH:
            data = _unmetafy(data)
        text = data.decode("utf-8", errors="replace").replace("\r", "")
        if fmt is Format.ZSH:
            entries = _zsh_entries(text)
        elif fmt is Format.FISH:
            entries = _fish_entries(text)
        else:
            skip = _CSH_TIME if fmt is Format.CSH else _BASH_TIME
            entries = [x for x in text.split("\n") if not skip.match(x)]
    return [e.strip() for e in entries if e.strip()]


def read_entries(hf: HistoryFile, limit: int) -> list[str]:
    """The newest `limit` commands, oldest first; [] when the file is missing or unreadable."""
    if limit <= 0:
        return []
    try:
        data = _read_tail(hf.path)
    except OSError:
        return []
    return parse(data, hf.format)[-limit:]


# --- writing -----------------------------------------------------------------------------------


def history_line(command: str) -> str:
    """What is shown and saved for a command: one line, redacted, capped."""
    return clip(redact_text(" ".join(command.split())), MAX_INPUT_CHARS)


def should_save(command: str) -> bool:
    """Like HIST_IGNORE_SPACE / ignorespace: ` cmd` (leading space) is never written."""
    return bool(command.strip()) and not command[:1].isspace()


def _uses_marker(path: Path, pattern: re.Pattern[str]) -> bool:
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - 4096))
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return False
    return any(pattern.match(x) for x in tail.splitlines())


def format_entry(hf: HistoryFile, line: str, now: float, extended: bool = False) -> bytes:
    stamp = int(now)
    if hf.format is Format.ZSH:
        text = f": {stamp}:0;{line}\n" if extended else f"{line}\n"
        return _metafy(text.encode("utf-8"))
    if hf.format is Format.FISH:
        escaped = line.replace("\\", "\\\\").replace("\n", "\\n")
        return f"- cmd: {escaped}\n  when: {stamp}\n".encode()
    if hf.format is Format.CSH:
        return f"#+{stamp}\n{line}\n".encode()
    return (f"#{stamp}\n{line}\n" if extended else f"{line}\n").encode()


def append(hf: HistoryFile, command: str, now: float | None = None) -> bool:
    """Append one command (redacted) the way the shell would. False if not written."""
    if not hf.writable or not should_save(command):
        return False
    marker = {Format.ZSH: _ZSH_EXTENDED, Format.BASH: _BASH_TIME}.get(hf.format)
    extended = marker is not None and _uses_marker(hf.path, marker)
    entry = format_entry(hf, history_line(command), time.time() if now is None else now, extended)
    try:
        hf.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(hf.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab") as f:
            f.write(entry)  # one write: O_APPEND keeps it whole beside a running shell
    except OSError as e:
        log.warning("could not save to shell history: %s", e.strerror or e)
        return False
    return True


class Appender:
    """Commands queued on the GUI thread, written oldest first by flush() on the pool.

    Each command queues before its flush job starts, and the lock lets one job drain the queue
    at a time, so the file keeps run order even when two pool jobs race. read() takes the same
    lock and adds what is still queued, so a re-read never loses a command that just ran.
    """

    def __init__(self) -> None:
        self._pending: deque[tuple[HistoryFile, str]] = deque()
        self._lock = threading.Lock()

    def queue(self, hf: HistoryFile, command: str) -> None:
        self._pending.append((hf, command))

    def flush(self) -> None:
        with self._lock:
            while self._pending:
                append(*self._pending.popleft())

    def read(self, hf: HistoryFile, limit: int) -> list[str]:
        with self._lock:
            queued = [history_line(c) for f, c in self._pending if f == hf and should_save(c)]
            return [*read_entries(hf, limit), *queued][-limit:] if limit > 0 else []
