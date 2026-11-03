"""Tab completion for the command input: paths and executables, local only. No GUI imports.

complete() looks only at the word before the cursor. In command position (the first word, or
after `|`, `;`, `&&`, `(`…) a word without `/` completes to PATH executables and builtins;
anything else completes to files and folders (relative to the session cwd, `~` expanded).
One match completes fully (`/` after a folder, a space after anything else); several extend
to their common prefix, or — when there is nothing to add — come back as `matches` to show.
Nothing is ever run. Directory reads can block on slow mounts, so call it off the GUI thread.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from somaari_terminal.builtins import BUILTINS

MAX_ENTRIES_PER_DIR = 5000  # stop reading a huge directory here
_BREAK_CHARS = frozenset(" \t|&;<>()")
_COMMAND_START = frozenset("|&;(")
_SPECIAL = frozenset(" \t\\'\"$`&|;<>()*?[]!#{}")

# PATH value -> (per-directory mtimes, executable names); refreshed when a directory changes.
_EXEC_CACHE: dict[str, tuple[tuple[float, ...], tuple[str, ...]]] = {}


@dataclass(frozen=True)
class Completion:
    line: str  # the new input text
    cursor: int  # the new cursor position
    matches: tuple[str, ...] = ()  # to show when nothing could be added (ambiguous)


def _word_start(before: str) -> int:
    """Index where the word ending at the cursor starts (backslash-escaped spaces stay in it)."""
    i = len(before)
    quote, start = "", 0
    # Find an unclosed quote first: inside one, the word starts at the quote.
    for pos, ch in enumerate(before):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"" and (pos == 0 or before[pos - 1] != "\\"):
            quote = ch
            start = pos
    if quote:
        return start
    while i > 0:
        ch = before[i - 1]
        escaped = i >= 2 and before[i - 2] == "\\"
        if ch in _BREAK_CHARS and not escaped:
            break
        i -= 1
    return i


def _unescape(text: str) -> str:
    out, i = [], 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            i += 1
        out.append(text[i])
        i += 1
    return "".join(out)


def _escape(text: str) -> str:
    return "".join("\\" + ch if ch in _SPECIAL else ch for ch in text)


def _command_position(prefix: str) -> bool:
    stripped = prefix.rstrip()
    return not stripped or stripped[-1] in _COMMAND_START


def _read_dir(directory: Path) -> list[os.DirEntry]:
    entries = []
    try:
        with os.scandir(directory) as it:
            for entry in it:
                entries.append(entry)
                if len(entries) >= MAX_ENTRIES_PER_DIR:
                    break
    except OSError:
        return []
    return entries


def _is_dir(entry: os.DirEntry) -> bool:
    try:
        return entry.is_dir()  # follows symlinks
    except OSError:
        return False


def executables(path_var: str) -> tuple[str, ...]:
    """Executable names on PATH (cached until one of its directories changes)."""
    dirs = [d for d in path_var.split(os.pathsep) if d]
    mtimes = []
    for d in dirs:
        try:
            mtimes.append(os.stat(d).st_mtime)
        except OSError:
            mtimes.append(-1.0)
    cached = _EXEC_CACHE.get(path_var)
    if cached is not None and cached[0] == tuple(mtimes):
        return cached[1]
    names: set[str] = set()
    for d in dirs:
        for entry in _read_dir(Path(d)):
            try:
                if entry.is_file() and os.access(entry.path, os.X_OK):
                    names.add(entry.name)
            except OSError:
                continue
    result = tuple(sorted(names))
    _EXEC_CACHE[path_var] = (tuple(mtimes), result)
    return result


def _common_prefix(names: list[str]) -> str:
    return os.path.commonprefix(names) if names else ""


def complete(line: str, cursor: int, cwd: Path, env: Mapping[str, str]) -> Completion | None:
    """Complete the word before `cursor`. None when there is nothing to complete."""
    cursor = max(0, min(cursor, len(line)))
    before, after = line[:cursor], line[cursor:]
    start = _word_start(before)
    raw = before[start:]
    quote = raw[0] if raw[:1] in ("'", '"') else ""
    body = raw[1:] if quote else raw
    word = body if quote else _unescape(body)
    if not word and not quote and _command_position(before[:start]):
        return None  # empty line or right after `|`: too many to be useful

    slash = body.rfind("/")
    raw_dir, raw_base = (body[: slash + 1], body[slash + 1 :]) if slash >= 0 else ("", body)
    base = raw_base if quote else _unescape(raw_base)

    if _command_position(before[:start]) and "/" not in word and not word.startswith("~"):
        names = sorted({*executables(env.get("PATH", "")), *BUILTINS})
        found = [(n, False) for n in names if n.startswith(word)]
    else:
        dir_text = raw_dir if quote else _unescape(raw_dir)
        home = env.get("HOME") or str(Path.home())
        if dir_text == "~/" or dir_text.startswith("~/"):
            directory = Path(home) / dir_text[2:]
        elif not dir_text and base.startswith("~") and "/" not in base:
            # `~` alone (or `~us`): just complete `~` to `~/`.
            return (
                Completion(before[:start] + raw + "/" + after, cursor + 1) if base == "~" else None
            )
        else:
            directory = cwd / dir_text if dir_text else cwd
        entries = _read_dir(directory)
        found = sorted(
            (e.name, _is_dir(e))
            for e in entries
            if e.name.startswith(base) and (base.startswith(".") or not e.name.startswith("."))
        )
    if not found:
        return None

    names = [n for n, _ in found]
    head = before[:start] + (quote + raw_dir)

    def put(text: str) -> str:
        return text if quote else _escape(text)

    if len(found) == 1:
        name, is_dir = found[0]
        suffix = "/" if is_dir else ((quote + " ") if quote else " ")
        new_before = head + put(name) + suffix
        rest = after.lstrip(" ") if suffix.endswith(" ") else after
        return Completion(new_before + rest, len(new_before))
    common = _common_prefix(names)
    if len(common) > len(base):
        new_before = head + put(common)
        return Completion(new_before + after, len(new_before))
    shown = tuple(n + ("/" if d else "") for n, d in found)
    return Completion(line, cursor, shown)
