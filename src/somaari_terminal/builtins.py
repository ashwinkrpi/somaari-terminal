"""Commands handled inside the app because they change session state (cd, export, …) or the view.

Only simple lines are builtins: anything with shell operators, redirection or command
substitution (`cd x && ls`, `history | grep y`) goes to the executor, where bash runs it.
"""

from __future__ import annotations

import glob
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from somaari_terminal.session import Session

BUILTINS = ("cd", "pwd", "export", "unset", "clear", "history", "exit", "help", "about")

_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_OPERATOR_CHARS = frozenset("|&;<>()")
_GLOB_CHARS = frozenset("*?[")

HELP_TEXT = """\
Version, developer and debug info: `about` (or the About button, Alt+A).
somaari-terminal builtins:
  cd [dir|-|~]      change directory (no argument = home, - = previous)
  pwd               print the current directory
  export [NAME=val] set session environment variables (no argument = list them)
  unset NAME        remove session environment variables
  history [N]       show command history (last N entries)
  clear             clear the output (also Ctrl+L)
  exit              close somaari-terminal (also Ctrl+D on an empty line)
  help              this text (also F1)
  about [copy]      version, developer and debug info (copy = to the clipboard)
Also understood:
  https://github.com, docs.python.org/3   open in the browser (also `open github.com`)
  ~/Downloads, report.pdf                 open with the default app (also `open downloads`)
  search raspberry pi, ? gpio pins        web search (also `search for`, `google`, `look up`)
  open vs code, launch files              start an installed application
Shell commands run here; sudo asks for its password here, and while a command runs, Enter
types into it. Full-screen programs (htop, vim, less, …) open in a separate terminal window.
Keys: Enter run · Up/Down history · Tab complete · Ctrl+C stop · Ctrl+D end input/close
      Ctrl+Shift+C/V copy/paste
      1–9 on an empty line pick from the last list of choices · Alt+E edit the AI's command
      Alt+R run · Alt+S stop · Ctrl+, settings · Ctrl+B or Alt+P show/hide the side panel
      Ctrl+2 History · Ctrl+3 Favourites · Ctrl+4 output (arrows/Shift select, Ctrl+C copy)
      Ctrl+1 or Esc back to the command box · F6 cycle
Side panel: Enter run · Shift+Enter insert · Menu/Shift+F10 menu · Ctrl+F filter
      History: Insert or * ★ · Favourites: Insert add · F2 edit · Delete · Ctrl+Up/Down move
Every key: docs/KEYBOARD-SHORTCUTS.md"""


class LineKind(StrEnum):
    # Values match gui.terminal_view.OutputKind so the GUI can map them directly.
    STDOUT = "stdout"
    STDERR = "stderr"
    SYSTEM = "system"


class Action(StrEnum):
    NONE = "none"
    CLEAR = "clear"
    EXIT = "exit"
    COPY = "copy"  # put BuiltinResult.clipboard on the clipboard


@dataclass
class BuiltinResult:
    lines: list[tuple[str, LineKind]] = field(default_factory=list)
    action: Action = Action.NONE
    cwd_changed: bool = False
    clipboard: str = ""
    is_help: bool = False  # the help text: a front end may show its own instead

    def out(self, text: str) -> BuiltinResult:
        self.lines.append((text, LineKind.STDOUT))
        return self

    def err(self, text: str) -> BuiltinResult:
        self.lines.append((text, LineKind.STDERR))
        return self


class _Unsupported(Exception):
    """The line needs a real shell (operators, command substitution, …)."""


def _home(env: dict[str, str]) -> str:
    return env.get("HOME") or str(Path.home())


def split_words(line: str, env: dict[str, str], cwd: Path) -> list[str] | None:
    """Split like a shell: quotes, backslashes, $VAR/${VAR}, leading ~ and globs.

    Returns None when the line needs a real shell (operators, $(…), backticks).
    """
    try:
        return _split(line, env, cwd)
    except _Unsupported:
        return None


def _split(line: str, env: dict[str, str], cwd: Path) -> list[str]:
    words: list[str] = []
    word: list[str] = []
    pattern: list[str] = []  # the word with quoted parts glob-escaped
    has_glob = False
    in_word = False
    i, n = 0, len(line)

    def add(text: str, quoted: bool) -> None:
        nonlocal in_word, has_glob
        if not text and not quoted:  # unquoted empty expansion makes no word, like bash
            return
        in_word = True
        word.append(text)
        if quoted:
            pattern.append(glob.escape(text))
        else:
            pattern.append(text)
            has_glob = has_glob or any(c in _GLOB_CHARS for c in text)

    def finish() -> None:
        nonlocal in_word, has_glob
        if in_word:
            text = "".join(word)
            matches = sorted(glob.glob("".join(pattern), root_dir=cwd)) if has_glob else []
            words.extend(matches or [text])
        word.clear()
        pattern.clear()
        in_word, has_glob = False, False

    def expand_var(j: int) -> tuple[str, int]:
        """line[j] == '$'. Returns (value, index after the reference)."""
        if j + 1 < n and line[j + 1] == "(":
            raise _Unsupported
        if j + 1 < n and line[j + 1] == "{":
            end = line.find("}", j + 2)
            name = line[j + 2 : end] if end != -1 else ""
            if not _NAME_RE.fullmatch(name):
                raise _Unsupported
            return env.get(name, ""), end + 1
        m = _NAME_RE.match(line, j + 1)
        if not m:
            return "$", j + 1
        return env.get(m.group(0), ""), m.end()

    def tilde_allowed() -> bool:
        so_far = "".join(word)
        if not in_word:
            return True
        # Assignment value, at its start or after a colon: NAME=~/x, PATH=$PATH:~/bin
        name, sep, _ = so_far.partition("=")
        return bool(sep) and _NAME_RE.fullmatch(name) is not None and so_far[-1] in "=:"

    while i < n:
        c = line[i]
        if c.isspace():
            finish()
            i += 1
        elif c == "'":
            end = line.find("'", i + 1)
            if end == -1:
                raise _Unsupported
            add(line[i + 1 : end], quoted=True)
            i = end + 1
        elif c == '"':
            i += 1
            in_word = True
            while True:
                if i >= n:
                    raise _Unsupported
                d = line[i]
                if d == '"':
                    i += 1
                    break
                if d == "`":
                    raise _Unsupported
                if d == "\\" and i + 1 < n and line[i + 1] in '$`"\\':
                    add(line[i + 1], quoted=True)
                    i += 2
                elif d == "$":
                    value, i = expand_var(i)
                    add(value, quoted=True)
                else:
                    add(d, quoted=True)
                    i += 1
        elif c == "\\":
            if i + 1 < n:
                add(line[i + 1], quoted=True)
            i += 2
        elif c == "$":
            value, i = expand_var(i)
            add(value, quoted=False)
        elif c == "`" or c in _OPERATOR_CHARS:
            raise _Unsupported
        elif c == "~" and tilde_allowed() and (i + 1 == n or line[i + 1] in "/ \t"):
            add(_home(env), quoted=True)
            i += 1
        else:
            add(c, quoted=False)
            i += 1
    finish()
    return words


def run_builtin(line: str, session: Session, history: Sequence[str] = ()) -> BuiltinResult | None:
    """Run `line` if it is a simple builtin invocation; None means "not a builtin"."""
    first = line.split(maxsplit=1)[0] if line.strip() else ""
    if first not in BUILTINS:
        return None
    words = split_words(line, session.env, session.cwd)
    if not words or words[0] not in BUILTINS:
        return None
    name, args = words[0], words[1:]
    return _HANDLERS[name](args, session, history)


def _cd(args: list[str], session: Session, _history: Sequence[str]) -> BuiltinResult:
    res = BuiltinResult()
    if len(args) > 1:
        return res.err("cd: too many arguments")
    arg = args[0] if args else _home(session.env)
    if arg == "":
        return res
    if arg == "-":
        if session.oldpwd is None:
            return res.err("cd: OLDPWD not set")
        target = session.oldpwd
        res.out(str(target))
    else:
        target = Path(os.path.normpath(session.cwd / arg))  # logical, like bash: keeps symlinks
    if not target.exists():
        return res.err(f"cd: no such file or directory: {arg}")
    if not target.is_dir():
        return res.err(f"cd: not a directory: {arg}")
    if not os.access(target, os.X_OK):
        return res.err(f"cd: permission denied: {arg}")
    session.change_dir(target)
    res.cwd_changed = True
    return res


def _pwd(args: list[str], session: Session, _history: Sequence[str]) -> BuiltinResult:
    return BuiltinResult().out(str(session.cwd))


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'


def _export(args: list[str], session: Session, _history: Sequence[str]) -> BuiltinResult:
    res = BuiltinResult()
    if not args or args == ["-p"]:
        for key in sorted(session.env):
            res.out(f"declare -x {key}={_quote(session.env[key])}")
        return res
    for arg in args:
        name, sep, value = arg.partition("=")
        if name.startswith("-"):
            res.err(f"export: unsupported option: {name}")
        elif not _NAME_RE.fullmatch(name):
            res.err(f"export: not a valid identifier: {arg}")
        elif sep:
            session.env[name] = value
        # `export NAME` without a value: variables are already exported here; nothing to do.
    return res


def _unset(args: list[str], session: Session, _history: Sequence[str]) -> BuiltinResult:
    res = BuiltinResult()
    for name in args:
        if name == "-v":
            continue
        if name.startswith("-"):
            res.err(f"unset: unsupported option: {name}")
        elif not _NAME_RE.fullmatch(name):
            res.err(f"unset: not a valid identifier: {name}")
        else:
            session.env.pop(name, None)
    return res


def _clear(args: list[str], session: Session, _history: Sequence[str]) -> BuiltinResult:
    return BuiltinResult(action=Action.CLEAR)


def _history(args: list[str], session: Session, history: Sequence[str]) -> BuiltinResult:
    res = BuiltinResult()
    if len(args) > 1 or (args and not args[0].isdigit()):
        return res.err("history: usage: history [N]")
    entries = list(enumerate(history, start=1))
    if args:
        count = int(args[0])
        entries = entries[-count:] if count else []
    width = len(str(len(history))) if history else 1
    for number, command in entries:
        res.out(f"{number:>{width}}  {command}")
    return res


def _exit(args: list[str], session: Session, _history: Sequence[str]) -> BuiltinResult:
    return BuiltinResult(action=Action.EXIT)


def _help(args: list[str], session: Session, _history: Sequence[str]) -> BuiltinResult:
    res = BuiltinResult(is_help=True)
    res.lines.extend((line, LineKind.SYSTEM) for line in HELP_TEXT.splitlines())
    return res


def _about(args: list[str], session: Session, _history: Sequence[str]) -> BuiltinResult:
    from somaari_terminal import about  # lazy: only when asked

    res = BuiltinResult()
    if args == ["copy"]:
        res.clipboard = about.debug_text()
        res.action = Action.COPY
        res.lines.append(("Debug info copied to the clipboard.", LineKind.SYSTEM))
        return res
    if args:
        return res.err("about: usage: about [copy]")
    res.lines.extend((line, LineKind.SYSTEM) for line in about.about_lines())
    return res


_HANDLERS = {
    "cd": _cd,
    "pwd": _pwd,
    "export": _export,
    "unset": _unset,
    "clear": _clear,
    "history": _history,
    "exit": _exit,
    "help": _help,
    "about": _about,
}
