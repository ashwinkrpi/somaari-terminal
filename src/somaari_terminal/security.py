"""Origin-aware command policy. Every shell command, typed or AI-proposed, goes through validate().

- Hard block (both origins, never runnable, not even with confirmation): recursive rm/chmod/chown
  on protected paths, mkfs, writes to disk devices or /boot, fork bombs, download-piped-to-shell,
  plus config `extra_blocked_patterns`.
- User origin: trusted, except privilege (sudo…) and the `user_confirm` patterns → confirm.
- AI origin: allow only if every simple command is on the read-only allowlist with no writes,
  substitution, background jobs or wrappers; otherwise confirm. Computed command names → block.

The verdict is final: nothing an AI returns can lower it; `ai_risk_hint` can only raise
allow → confirm. Parsing uses tree-sitter-bash (lazy import; `warm()` loads it off the GUI thread).
The only I/O is shutil.which() (is this `pip` inside the active venv?). No Qt.
"""

from __future__ import annotations

import functools
import posixpath
import re
import shlex
import shutil
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from somaari_terminal.config import SecurityConfig
from somaari_terminal.patterns import (
    CommandPattern,
    has_flag,
    matches_anywhere_parts,
    matches_leading_parts,
    parse_pattern,
    split_args,
)

if TYPE_CHECKING:
    from tree_sitter import Node, Parser

Origin = Literal["user", "ai"]
Word = str | None  # None: only known when the command runs ($(…), $1, arithmetic, …)


class Verdict(StrEnum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    BLOCK = "block"


_RANK = {Verdict.ALLOW: 0, Verdict.CONFIRM: 1, Verdict.BLOCK: 2}


class ParsedCommand(BaseModel):
    """One simple command after quote removal and unwrapping (`sudo env X=1 /bin/rm` → rm)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    program: str | None  # basename; None when the name itself is computed at run time
    argv: list[str]  # as the user sees it; computed words keep their source text
    wrappers: list[str] = Field(default_factory=list)
    privileged: bool = False
    dynamic: bool = False  # name or script body only known at run time


class ValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    command: str
    origin: Origin
    verdict: Verdict
    reasons: list[str]
    commands: list[ParsedCommand]
    privileged: bool  # approved commands must run in the external terminal (password prompt)
    parse_ok: bool


# --- built-in policy (config can only add) -------------------------------------------------

BUILTIN_PROTECTED = (
    "/",
    "/home",
    "/root",
    "/etc",
    "/usr",
    "/boot",
    "/boot/firmware",
    "/bin",
    "/sbin",
    "/lib",
    "/lib32",
    "/lib64",
    "/var",
    "/opt",
    "/srv",
    "/dev",
    "/proc",
    "/sys",
    "/run",
    "/mnt",
    "/media",
)
BUILTIN_DEVICE_PATTERNS = (
    r"^/dev/(sd[a-z]|hd[a-z]|vd[a-z]|xvd[a-z]|mmcblk\d|nvme\d|md\d|dm-\d|loop\d|disk/|mapper/)",
)
BOOT_ROOT = "/boot"

PRIVILEGE_WRAPPERS = frozenset({"sudo", "doas", "pkexec"})
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish"})
SCRIPT_SINKS = SHELLS | {"source", ".", "eval"}
DOWNLOADERS = frozenset({"curl", "wget"})
DELETERS = frozenset({"rm", "shred", "unlink"})

# Options that take a separate value, per transparent wrapper (so `sudo -u root rm` → rm).
WRAPPER_VALUE_OPTS: dict[str, frozenset[str]] = {
    "sudo": frozenset(
        [
            "-u",
            "-g",
            "-h",
            "-p",
            "-C",
            "-D",
            "-r",
            "-t",
            "-U",
            "-T",
            "-R",
            "--user",
            "--group",
            "--host",
            "--prompt",
            "--close-from",
            "--chdir",
            "--role",
            "--type",
            "--other-user",
            "--command-timeout",
            "--chroot",
        ]
    ),
    "doas": frozenset({"-u", "-C"}),
    "pkexec": frozenset({"--user"}),
    "command": frozenset(),
    "builtin": frozenset(),
    "exec": frozenset({"-a"}),
    "env": frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "ionice": frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}),
    "setsid": frozenset(),
    "time": frozenset({"-f", "-o", "--format", "--output"}),
    "xargs": frozenset(
        [
            "-a",
            "-d",
            "-E",
            "-I",
            "-L",
            "-n",
            "-P",
            "-s",
            "--arg-file",
            "--delimiter",
            "--max-args",
            "--max-procs",
            "--max-chars",
            "--max-lines",
            "--replace",
            "--eof",
            "--process-slot-var",
        ]
    ),
    "watch": frozenset({"-n", "--interval", "-q", "--equexit"}),
    "coproc": frozenset(),
}
SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
# find predicates that narrow what -delete/-exec touch (without one, `find / -delete` is total).
FIND_FILTERS = frozenset(
    [
        "-name",
        "-iname",
        "-path",
        "-ipath",
        "-wholename",
        "-iwholename",
        "-regex",
        "-iregex",
        "-lname",
        "-ilname",
        "-inum",
        "-samefile",
        "-newer",
        "-mtime",
        "-mmin",
        "-ctime",
        "-cmin",
        "-atime",
        "-amin",
        "-size",
        "-empty",
        "-user",
        "-group",
        "-uid",
        "-gid",
        "-perm",
    ]
)
FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})

WRITE_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", "<>"})
MAX_DEPTH = 4  # nested `bash -c "…"` / eval re-parses
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
FORK_BOMB_TEXT = re.compile(r"([\w:.]+)\s*\(\s*\)\s*\{[^}]*?\1\s*\|\s*\1")
PIPE_TO_SHELL_TEXT = re.compile(
    r"\b(curl|wget)\b[^|;&]*\|\s*(sudo\s+(-\S+\s+)*)?(ba|z|da|k|mk)?sh\b"
)
GLOB = re.compile(r"[*?\[]")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
_PIP_PROG_RE = re.compile(r"pip3?(\.\d+)?")
_PYTHON_PROG_RE = re.compile(r"python3?(\.\d+)?")
_FALLBACK_HOME_RE = re.compile(r"\$\{?HOME\}?")


@functools.lru_cache(maxsize=64)
def _compiled_regexes(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p) for p in patterns)


@functools.lru_cache(maxsize=64)
def _rules_by_program(patterns: tuple[str, ...]) -> dict[str, tuple[CommandPattern, ...]]:
    grouped: dict[str, list[CommandPattern]] = {}
    for raw in patterns:
        pat = parse_pattern(raw)
        grouped.setdefault(pat.program, []).append(pat)
    return {prog: tuple(items) for prog, items in grouped.items()}


@dataclass(frozen=True)
class SecurityContext:
    """What validate() may look at: session cwd/env (for $VAR, ~ and PATH) and the config."""

    cwd: Path
    env: Mapping[str, str]
    config: SecurityConfig
    home: Path = field(default_factory=Path.home)

    @classmethod
    def create(cls, cwd: Path, env: Mapping[str, str], config: SecurityConfig) -> SecurityContext:
        return cls(cwd=cwd, env=dict(env), config=config, home=Path.home())


# --- parser ----------------------------------------------------------------------------------

_parser_lock = threading.RLock()
_parser: Parser | None = None


def _get_parser() -> Parser:
    global _parser
    with _parser_lock:
        if _parser is None:
            import tree_sitter
            import tree_sitter_bash

            _parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_bash.language()))
        return _parser


def warm() -> None:
    """Import and build the parser (~80 ms on the Pi). Call from a worker at startup."""
    _get_parser()


def _parse(text: str) -> Node:
    with _parser_lock:
        return _get_parser().parse(text.encode("utf-8", "surrogateescape")).root_node


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", "replace")


# --- word evaluation -------------------------------------------------------------------------

_ANSI_C = re.compile(
    r"\\(x[0-9A-Fa-f]{1,2}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|[0-7]{1,3}|c.|.)", re.S
)
_ANSI_SIMPLE = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}


def _ansi_c(body: str) -> str:
    def rep(m: re.Match[str]) -> str:
        g = m.group(1)
        if g[0] in "xuU" and len(g) > 1:
            return chr(min(int(g[1:], 16), 0x10FFFF))
        if g[0] in "01234567":
            return chr(int(g, 8) & 0xFF)
        if g[0] == "c" and len(g) == 2:
            return chr(ord(g[1].upper()) ^ 0x40)
        return _ANSI_SIMPLE.get(g, "\\" + g)

    return _ANSI_C.sub(rep, body)


def _unescape_unquoted(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: "" if m.group(1) == "\n" else m.group(1), s, flags=re.S)


def _unescape_double(s: str) -> str:
    return re.sub(r'\\([$`"\\\n])', lambda m: "" if m.group(1) == "\n" else m.group(1), s)


# --- analysis --------------------------------------------------------------------------------


@dataclass
class _Cmd:
    name: str  # argv[0] as written (after quote removal), e.g. /bin/rm
    program: str | None
    args: list[Word]
    display: list[str]
    wrappers: tuple[str, ...] = ()
    privileged: bool = False
    dynamic: bool = False
    assignments: bool = False  # FOO=1 prefix / env FOO=1
    via: str | None = None  # "xargs" / "find -exec": runs once per found item
    cwd: str | None = None  # where it runs (after any earlier `cd` on the line)


@dataclass
class _Frame:
    """Wrappers inherited by commands parsed from a string (`sudo bash -c "…"`)."""

    wrappers: tuple[str, ...] = ()
    privileged: bool = False
    depth: int = 0


class _Here:
    """Default for path helpers: the cwd at this point of the walk."""


HERE = _Here()


class _Analysis:
    def __init__(self, ctx: SecurityContext):
        self.ctx = ctx
        # Tracks `cd` through the line; None once it changes to somewhere computed.
        self.cwd: str | None = posixpath.normpath(str(ctx.cwd))
        self.home = posixpath.normpath(str(ctx.home))
        self.vars: dict[str, str | None] = {}  # assigned in this command line; None = unknown
        self.commands: list[_Cmd] = []
        self.blocks: list[str] = []
        self.dynamic: list[str] = []  # computed command names/bodies (user: confirm, AI: block)
        self.ai_issues: list[str] = []  # structural reasons AI output needs confirmation
        self.write_redirects: list[Word] = []
        self.frame = _Frame()
        cfg = ctx.config
        self.protected = self._protected_paths(cfg.protected_paths)
        self.device_res = _compiled_regexes((*BUILTIN_DEVICE_PATTERNS, *cfg.block_device_patterns))

    def _protected_paths(self, extra: Sequence[str]) -> list[str]:
        out = [*BUILTIN_PROTECTED, self.home]
        for p in extra:
            out.append(self.home + p[1:] if p.startswith("~") else p)
        return [posixpath.normpath(p) for p in out]

    # --- paths --------------------------------------------------------------------------

    def _norm(self, path: str, cwd: str | None | _Here = HERE) -> str | None:
        """Absolute, normalised (no symlink resolution: that would be I/O). None if unknowable."""
        base = self.cwd if isinstance(cwd, _Here) else cwd
        if not path.startswith("/"):
            if base is None:
                return None
            path = posixpath.join(base, path)
        p = posixpath.normpath(path)
        return "/" + p.lstrip("/") if p.startswith("//") else p

    def protected_target(self, arg: Word, cwd: str | None | _Here = HERE) -> str | None:
        """The protected path `arg` equals, contains, or globs over — or None."""
        if arg is None or arg == "":
            return None
        p = self._norm(arg, cwd)
        if p is None:
            return None
        parts = p.split("/")
        for i, part in enumerate(parts):
            if GLOB.search(part):  # `/*`, `~/*`, `/e*`: judge the directory being expanded
                p = "/".join(parts[:i]) or "/"
                break
        prefix = p.rstrip("/") + "/"
        for q in self.protected:
            if q == p or q.startswith(prefix):
                return q
        return None

    def is_device(self, arg: Word, cwd: str | None | _Here = HERE) -> bool:
        p = self._norm(arg, cwd) if arg else None
        return p is not None and any(r.search(p) for r in self.device_res)

    def is_boot(self, arg: Word, cwd: str | None | _Here = HERE) -> bool:
        p = self._norm(arg, cwd) if arg else None
        return p is not None and (p == BOOT_ROOT or p.startswith(BOOT_ROOT + "/"))

    def change_dir(self, args: Sequence[Word]) -> None:
        """Follow `cd`/`pushd` so later relative targets (`rm -rf *`) are judged where they run."""
        positionals = split_args(args)[0]
        target = positionals[0] if positionals else self.home
        if target == "-":
            target = self.ctx.env.get("OLDPWD")
        self.cwd = self._norm(target) if target else None

    # --- variables and words ----------------------------------------------------------------

    def lookup(self, name: str) -> tuple[Word, bool]:
        """(value, is_set). Unset variables expand to "" exactly as bash does."""
        if not NAME.fullmatch(name):
            return None, True  # $1, $@, $?, … are only known at run time
        if name in self.vars:
            return self.vars[name], True
        if name in self.ctx.env:
            return self.ctx.env[name], True
        return "", False

    def value(self, node: Node, first: bool = True) -> Word:
        t = node.type
        if t == "command_name":
            kids = node.named_children
            return self.value(kids[0], first) if len(kids) == 1 else None
        if t == "word":
            return self._word(_text(node), first)
        if t == "number":
            return _text(node)
        if t == "raw_string":
            return _text(node)[1:-1]
        if t == "ansi_c_string":
            return _ansi_c(_text(node)[2:-1])
        if t in ("string", "translated_string"):
            out = []
            for child in node.named_children:
                if child.type == "string_content":
                    out.append(_unescape_double(_text(child)))
                    continue
                value = self.value(child, first=False)
                if value is None:
                    return None
                out.append(value)
            return "".join(out)
        if t == "concatenation":
            out = []
            for i, child in enumerate(node.children):
                value = self.value(child, first and i == 0) if child.is_named else _text(child)
                if value is None:
                    return None
                out.append(value)
            return "".join(out)
        if t == "simple_expansion":
            kids = node.named_children
            if len(kids) == 1 and kids[0].type == "variable_name":
                return self.lookup(_text(kids[0]))[0]
            return None
        if t == "expansion":
            return self._expansion(node)
        return None  # command/process substitution, arithmetic, brace expansion, …

    def _word(self, raw: str, first: bool) -> Word:
        if first and raw.startswith("~"):
            prefix, _, rest = raw[1:].partition("/")
            if prefix == "":
                base: Word = self.home
            elif prefix == "+":
                base = self.cwd
            elif prefix == "-":
                base = self.ctx.env.get("OLDPWD")
            elif prefix == self.ctx.env.get("USER"):
                base = self.home
            else:
                base = None  # ~otheruser
            if base is None:
                return None
            return base + ("/" + _unescape_unquoted(rest) if raw[1:].find("/") >= 0 else "")
        return _unescape_unquoted(raw)

    def _expansion(self, node: Node) -> Word:
        named = node.named_children
        ops = [c.type for c in node.children if not c.is_named and c.type not in ("${", "}")]
        if not named or named[0].type != "variable_name":
            return None
        value, is_set = self.lookup(_text(named[0]))
        if not ops and len(named) == 1:
            return value
        if ops in ([":-"], ["-"], [":="], ["="]) and len(named) == 2:
            if value is None:
                return None
            use_default = value == "" if ops[0].startswith(":") else not is_set
            return self.value(named[1], first=False) if use_default else value
        return None

    # --- tree walk ----------------------------------------------------------------------

    def walk_text(self, text: str) -> bool:
        """Parse and walk; False if the text does not parse cleanly."""
        root = _parse(text)
        if root.has_error:
            return False
        self.walk(root)
        return True

    def walk(self, node: Node) -> None:
        t = node.type
        if t == "command":
            self._command(node)
        elif t in ("command_substitution", "process_substitution"):
            self.ai_issues.append("uses command substitution")
            self._subshell(node)
        elif t == "subshell":
            self._subshell(node)
        elif t == "function_definition":
            self._function(node)
        elif t == "variable_assignment":
            self._assign(node)
        elif t == "declaration_command" or t == "unset_command":
            self._declaration(node)
        elif t in ("for_statement", "select_statement"):
            var = node.child_by_field_name("variable")
            if var is not None:
                self.vars[_text(var)] = None
            self._children(node)
        elif t == "file_redirect":
            self._redirect(node)
        elif t == "pipeline":
            self._pipeline(node)
        elif t == "&":
            self.ai_issues.append("runs in the background (&)")
        else:
            self._children(node)

    def _subshell(self, node: Node, whole: bool = False) -> None:
        """cd and variables set inside ( … ), $( … ) or a pipeline stage do not leak out."""
        cwd, saved = self.cwd, dict(self.vars)
        if whole:
            self.walk(node)
        else:
            self._children(node)
        self.cwd, self.vars = cwd, saved

    def _children(self, node: Node) -> None:
        for child in node.children:
            self.walk(child)

    def _function(self, node: Node) -> None:
        self.ai_issues.append("defines a shell function")
        name_node = node.child_by_field_name("name")
        body = node.child_by_field_name("body")
        if name_node is not None and body is not None:
            name = _text(name_node)
            start = len(self.commands)
            self.walk(body)
            calls_self = any(c.name == name for c in self.commands[start:])
            body_text = _text(body)
            if calls_self and ("|" in body_text or "&" in body_text):
                self.blocks.append(f"fork bomb: `{name}` keeps starting copies of itself")
        else:
            self._children(node)

    def _assign(self, node: Node) -> None:
        name = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if value is not None:
            self.walk(value)
        if name is None:
            return
        op = next((c.type for c in node.children if not c.is_named), "=")
        if op != "=":
            self.vars[_text(name)] = None
            return
        self.vars[_text(name)] = "" if value is None else self.value(value)
        self.ai_issues.append("sets shell variables")

    def _declaration(self, node: Node) -> None:
        keyword = node.children[0]
        args: list[Word] = []
        display: list[str] = []
        for child in node.named_children:
            if child.type == "variable_assignment":
                self._assign(child)
            else:
                self._children(child)
            args.append(self.value(child) if child.type != "variable_assignment" else _text(child))
            display.append(_text(child))
        prog = keyword.type
        self._record(_Cmd(name=prog, program=prog, args=args, display=[prog, *display]))

    def _redirect(self, node: Node) -> None:
        op = next((c.type for c in node.children if not c.is_named), "")
        dest = node.child_by_field_name("destination")
        if dest is None:
            return
        self.walk(dest)
        target = self.value(dest)
        if op == ">&" and (target is None or not target.isdigit()) and target != "-":
            op = ">"  # `>& file` writes a file; `2>&1` only duplicates a descriptor
        if op not in WRITE_REDIRECTS:
            return
        self.write_redirects.append(target)
        self._check_write_target(target, "redirect")

    def _check_write_target(self, target: Word, how: str) -> None:
        if self.is_device(target):
            self.blocks.append(f"writes to disk device {target} ({how})")
        elif self.is_boot(target):
            self.blocks.append(f"writes to {target} on the boot partition ({how})")

    def _pipeline(self, node: Node) -> None:
        stages: list[list[_Cmd]] = []
        for child in node.children:
            if not child.is_named:
                self.walk(child)
                continue
            start = len(self.commands)
            self._subshell(child, whole=True)  # each pipeline stage is its own subshell
            stages.append(self.commands[start:])
        seen_download = False
        for stage in stages:
            if seen_download and any(c.program in SCRIPT_SINKS for c in stage):
                self.blocks.append("pipes a download straight into a shell (curl | sh)")
                break
            seen_download = seen_download or any(c.program in DOWNLOADERS for c in stage)

    def _command(self, node: Node) -> None:
        assignments = False
        name_node = node.child_by_field_name("name")
        words = [
            *([name_node] if name_node is not None else []),
            *node.children_by_field_name("argument"),
        ]
        for child in node.children:
            if child.type == "variable_assignment":
                assignments = True
                value = child.child_by_field_name("value")
                if value is not None:
                    self.walk(value)
            elif child.is_named and child not in words:
                self.walk(child)  # redirects
        if name_node is None:
            if assignments:
                self.ai_issues.append("sets environment variables")
            return
        start = len(self.commands)
        for w in words:
            if w.child_count:
                self.walk(w)  # substitutions inside words: their commands are analysed too
        substituted = self.commands[start:]
        argv = [self.value(w) for w in words]
        display = [_text(w) for w in words]
        made = self.analyse_argv(argv, display, assignments=assignments)
        if any(c.program in DOWNLOADERS for c in substituted) and any(
            c.program in SCRIPT_SINKS for c in made
        ):
            self.blocks.append("runs a downloaded script (e.g. bash <(curl …))")
        if len(made) == 1 and made[0].program in ("cd", "pushd") and not made[0].wrappers:
            self.change_dir(made[0].args)
        if any(c.program == "read" for c in made):
            for c in made:
                for a in split_args(c.args)[0]:
                    if a is not None and NAME.fullmatch(a):
                        self.vars[a] = None

    # --- argv-level analysis (shared with the fallback scanner) ---------------------------

    def _record(self, cmd: _Cmd) -> _Cmd:
        cmd.wrappers = self.frame.wrappers + cmd.wrappers
        cmd.privileged = cmd.privileged or self.frame.privileged
        cmd.cwd = self.cwd
        self.commands.append(cmd)
        return cmd

    def analyse_argv(
        self,
        argv: list[Word],
        display: list[str],
        wrappers: tuple[str, ...] = (),
        privileged: bool = False,
        assignments: bool = False,
        via: str | None = None,
    ) -> list[_Cmd]:
        """Unwrap and record one simple command; returns every command it produced."""
        if not argv:
            return []
        if argv[0] is None:
            self.dynamic.append(f"the command name `{display[0]}` is only known when it runs")
            cmd = _Cmd(
                display[0], None, argv[1:], display, wrappers, privileged, True, assignments, via
            )
            return [self._record(cmd)]
        name = argv[0]
        prog = posixpath.basename(name.rstrip("/")) or name
        args = argv[1:]
        base = _Cmd(name, prog, args, display, wrappers, privileged, False, assignments, via)

        def plain() -> list[_Cmd]:
            made = [self._record(base)]
            if prog == "find":
                made += self._find_exec(base)
            return made

        def inner(rest: list[Word], **kw: Any) -> list[_Cmd]:
            if not rest:
                return plain()
            offset = len(argv) - len(rest)
            return self.analyse_argv(
                rest,
                display[offset:],
                wrappers + (prog,),
                privileged or prog in PRIVILEGE_WRAPPERS or prog == "su",
                assignments or kw.get("assignments", False),
                kw.get("via", via),
            )

        if prog in WRAPPER_VALUE_OPTS:
            rest, opts, ok = _skip_options(args, WRAPPER_VALUE_OPTS[prog])
            if not ok:
                return self._dynamic_body(base, f"`{prog}` options are only known when it runs")
            if prog in PRIVILEGE_WRAPPERS:
                base.privileged = True
                if any(o in opts for o in ("-e", "--edit", "-l", "--list", "-v", "-k", "-K")):
                    return plain()
            if prog == "command" and any(has_flag(opts, f) for f in ("-v", "-V")):
                return plain()
            if prog == "ionice" and any(has_flag(opts, f) for f in ("-p", "-P", "-u")):
                return plain()
            if prog == "env":
                split = _option_value(args, ("-S", "--split-string"))
                if split is not None:
                    return self._reparse(base, [split, *rest], via)
                env_assign = False
                while rest and rest[0] is not None and ASSIGNMENT.match(rest[0]):
                    rest, env_assign = rest[1:], True
                if not rest:
                    return plain()
                return inner(rest, assignments=env_assign)
            if prog == "timeout":
                rest = rest[1:]  # the duration
            if prog == "watch":
                if not rest:
                    return plain()
                if "-x" in opts or "--exec" in opts:
                    return inner(rest)
                return self._reparse(base, rest, via)  # watch runs its args via sh -c
            if prog == "xargs":
                if not rest:
                    return plain()
                offset = len(argv) - len(rest)
                return self.analyse_argv(  # found items are appended as extra arguments
                    [*rest, None],
                    [*display[offset:], "{}"],
                    wrappers + (prog,),
                    privileged,
                    assignments,
                    "xargs",
                )
            return inner(rest)
        if prog == "su":
            base.privileged = True
            cmd_str = _option_value(args, ("-c", "--command"))
            if cmd_str is None and not any(a is None for a in args):
                return plain()
            return self._reparse(base, [cmd_str], via, wrapper="su")
        if prog in SHELLS:
            mode, script = _shell_c(args)
            if mode == "dynamic":
                return self._dynamic_body(base, f"`{prog}` options are only known when it runs")
            if mode == "c":
                return self._reparse(base, [script], via, wrapper=prog)
            return plain()
        if prog == "eval":
            return self._reparse(base, args, via, wrapper="eval")
        return plain()

    def _find_exec(self, find: _Cmd) -> list[_Cmd]:
        made: list[_Cmd] = []
        args = find.args
        i = 0
        while i < len(args):
            if args[i] in FIND_EXEC:
                j = i + 1
                while j < len(args) and args[j] not in (";", "+"):
                    j += 1
                seg = args[i + 1 : j]
                if seg:
                    offset = 1 + i + 1
                    made += self.analyse_argv(
                        seg, find.display[offset : offset + len(seg)], ("find",), via="find -exec"
                    )
                i = j
            i += 1
        return made

    def _dynamic_body(self, base: _Cmd, reason: str) -> list[_Cmd]:
        base.dynamic = True
        self.dynamic.append(reason)
        return [self._record(base)]

    def _reparse(
        self, base: _Cmd, parts: list[Word], via: str | None, wrapper: str | None = None
    ) -> list[_Cmd]:
        """`bash -c STR`, `su -c STR`, `eval ARGS`, `watch ARGS`: analyse the string itself."""
        what = wrapper or base.program or "?"
        if any(p is None for p in parts) or self.frame.depth >= MAX_DEPTH:
            return self._dynamic_body(
                base, f"the script given to `{what}` is only known when it runs"
            )
        text = " ".join(p for p in parts if p is not None)
        outer = self.frame
        self.frame = _Frame(
            wrappers=outer.wrappers + base.wrappers + (what,),
            privileged=outer.privileged or base.privileged,
            depth=outer.depth + 1,
        )
        start = len(self.commands)
        try:
            ok = self.walk_text(text)
        finally:
            self.frame = outer
        if not ok:
            self.dynamic.append(f"the script given to `{what}` does not parse")
            scan_fallback(self, text)
        made = self.commands[start:]
        return made or [self._record(base)]


def _skip_options(
    args: list[Word], value_opts: frozenset[str]
) -> tuple[list[Word], list[str], bool]:
    """Skip a wrapper's options: (rest, options seen, ok). ok is False if an option is computed."""
    opts: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a is None:
            return args[i:], opts, False
        if a == "--":
            return args[i + 1 :], opts, True
        if not a.startswith("-") or a == "-":
            break
        opts.append(a)
        i += 1
        if a.startswith("--"):
            if "=" not in a and a in value_opts:
                i += 1
            continue
        if a in value_opts:
            i += 1
            continue
        # Short cluster: `-Eu root` takes a value when the value option is last.
        for k, letter in enumerate(a[1:], start=1):
            if f"-{letter}" in value_opts:
                if k == len(a) - 1:
                    i += 1
                break
    return args[i:], opts, True


def _option_value(args: Sequence[Word], names: tuple[str, ...]) -> Word:
    """The value of the first option in `names` (`-c X`, `--command=X`); None if absent/computed."""
    for i, a in enumerate(args):
        if a is None:
            continue
        for n in names:
            if a == n:
                return args[i + 1] if i + 1 < len(args) else None
            if n.startswith("--") and a.startswith(n + "="):
                return a.split("=", 1)[1]
    return None


def _shell_c(args: Sequence[Word]) -> tuple[str, Word]:
    """For `bash [opts] -c STR`: ("c", STR). A script file or stdin: ("plain", None)."""
    c_mode = False
    i = 0
    while i < len(args):
        a = args[i]
        if a is None:  # a computed -c script, or a computed script file (bash <(…))
            return ("c", None) if c_mode else ("plain", None)
        if a == "--":
            i += 1
            break
        if a in SHELL_VALUE_OPTS:
            i += 2
            continue
        if (a.startswith("-") or a.startswith("+")) and len(a) > 1:
            if not a.startswith("--") and "c" in a[1:]:
                c_mode = True
            i += 1
            continue
        break
    if not c_mode:
        return "plain", None
    return ("c", args[i]) if i < len(args) else ("plain", None)


# --- fallback when the text does not parse ---------------------------------------------------


def scan_fallback(analysis: _Analysis, text: str) -> None:
    """Best-effort hard-block scan of text tree-sitter rejected (unbalanced quotes, …)."""
    if FORK_BOMB_TEXT.search(text):
        analysis.blocks.append("fork bomb")
    if PIPE_TO_SHELL_TEXT.search(text):
        analysis.blocks.append("pipes a download straight into a shell (curl | sh)")
    try:
        tokens = _shlex_tokens(text)
    except ValueError:
        tokens = _shlex_tokens(text.replace('"', " ").replace("'", " "))
    segment: list[str] = []
    for tok in [*tokens, ";"]:
        if tok and all(ch in ";&|()<>" for ch in tok):
            if segment:
                _fallback_segment(analysis, segment)
            segment = [tok] if tok in (">", ">>", ">|", "&>", "<>") else []
        else:
            segment.append(tok)


def _shlex_tokens(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    return list(lexer)


def _fallback_segment(analysis: _Analysis, tokens: list[str]) -> None:
    if tokens and tokens[0] in (">", ">>", ">|", "&>", "<>"):
        if len(tokens) > 1:
            analysis._check_write_target(_fallback_word(analysis, tokens[1]), "redirect")
        tokens = tokens[2:]
    while tokens and ASSIGNMENT.match(tokens[0]):
        tokens = tokens[1:]
    words = [_fallback_word(analysis, t) for t in tokens]
    analysis.analyse_argv(words, list(tokens))


def _fallback_word(analysis: _Analysis, tok: str) -> Word:
    if tok == "~" or tok.startswith("~/"):
        tok = analysis.home + tok[1:]
    if "$" in tok:
        tok = _FALLBACK_HOME_RE.sub(analysis.home, tok)
    return None if ("$" in tok or "`" in tok) else tok


# --- rules -----------------------------------------------------------------------------------


def _hard_blocks(a: _Analysis, cmd: _Cmd) -> list[str]:
    prog = cmd.program
    if prog is None:
        return []
    out: list[str] = []
    positionals, options = split_args(cmd.args)
    shown = " ".join(cmd.display)
    if prog == "rm":
        if has_flag(options, "--no-preserve-root"):
            out.append(f"`{shown}` disables rm's protection of /")
        if any(has_flag(options, f) for f in ("-r", "-R", "--recursive")):
            for t in positionals:
                hit = a.protected_target(t, cmd.cwd)
                if hit:
                    out.append(f"recursive delete of {_show(a, hit)} (protected path)")
        for t in positionals:
            if a.is_boot(t, cmd.cwd):
                out.append(f"deletes {t} on the boot partition")
    elif prog in ("chmod", "chown", "chgrp"):
        if has_flag(options, "-R") or has_flag(options, "--recursive"):
            for t in positionals:
                hit = a.protected_target(t, cmd.cwd)
                if hit:
                    out.append(f"recursive {prog} on {_show(a, hit)} (protected path)")
    elif prog.startswith("mkfs") or prog in ("mke2fs", "mkdosfs", "mkntfs", "mkexfatfs"):
        out.append(f"`{prog}` formats a filesystem")
    elif prog == "find":
        out += _find_blocks(a, cmd)
    for target, how in _write_targets(cmd, positionals, options):
        if a.is_device(target, cmd.cwd):
            out.append(f"writes to disk device {target} ({how})")
        elif a.is_boot(target, cmd.cwd):
            out.append(f"writes to {target} on the boot partition ({how})")
    return out


def _write_targets(
    cmd: _Cmd, positionals: list[Word], options: Sequence[str]
) -> list[tuple[Word, str]]:
    prog, args = cmd.program, cmd.args
    if prog == "dd":
        return [(x[3:], "dd of=") for x in args if x is not None and x.startswith("of=")]
    if prog in ("tee", "shred", "truncate"):
        return [(t, prog) for t in positionals]
    if prog in ("cp", "mv", "install", "rsync", "ln"):
        dest = _option_value(args, ("-t", "--target-directory"))
        if dest is not None:
            return [(dest, prog)]
        return [(positionals[-1], prog)] if len(positionals) >= 2 else []
    if prog == "sed" and (has_flag(options, "-i") or has_flag(options, "--in-place")):
        return [(t, "sed -i") for t in positionals]
    return []


def _find_blocks(a: _Analysis, cmd: _Cmd) -> list[str]:
    roots: list[Word] = []
    for arg in cmd.args:
        if arg is not None and (arg.startswith("-") or arg in ("(", "!", ")")):
            if arg in ("-H", "-L", "-P") and not roots:
                continue
            break
        roots.append(arg)
    hits = [h for h in (a.protected_target(r, cmd.cwd) for r in roots) if h]
    if not hits or any(x in FIND_FILTERS for x in cmd.args):
        return []
    deletes = "-delete" in cmd.args
    exec_progs = {
        posixpath.basename(cmd.args[i + 1] or "")
        for i, x in enumerate(cmd.args[:-1])
        if x in FIND_EXEC
    }
    if deletes or exec_progs & DELETERS:
        return [f"deletes everything under {_show(a, hits[0])} (protected path)"]
    return []


def _show(a: _Analysis, path: str) -> str:
    return "~" if path == a.home else path


def _confirms(
    a: _Analysis,
    cmd: _Cmd,
    rules_by_prog: Mapping[str, tuple[CommandPattern, ...]],
    origin: Origin,
) -> list[str]:
    out: list[str] = []
    prog = cmd.program
    if prog is None:
        return out
    if cmd.privileged and (origin == "ai" or a.ctx.config.confirm_user_sudo):
        who = next((w for w in cmd.wrappers if w in PRIVILEGE_WRAPPERS or w == "su"), prog)
        out.append(f"runs as root ({who})")
    rules = rules_by_prog.get(prog)
    if rules:
        positionals, options = split_args(cmd.args)
        for rule in rules:
            if matches_anywhere_parts(rule, positionals, options):
                out.append(rule.reason)
    if _pip_outside_venv(a, cmd):
        out.append("pip install outside a virtual environment changes system Python")
    if _kill_critical(cmd):
        out.append("kill -9 on PID 1, 0 or every process")
    if cmd.via and prog in DELETERS:
        out.append(f"deletes every file {cmd.via.split()[0]} finds")
    return out


def _pip_outside_venv(a: _Analysis, cmd: _Cmd) -> bool:
    prog = cmd.program or ""
    if _PIP_PROG_RE.fullmatch(prog):
        rest = cmd.args
    elif _PYTHON_PROG_RE.fullmatch(prog):
        try:
            m = cmd.args.index("-m")
        except ValueError:
            return False
        if cmd.args[m + 1 : m + 2] != ["pip"]:
            return False
        rest = cmd.args[m + 2 :]
    else:
        return False
    positionals, options = split_args(rest)
    if positionals[:1] != ["install"]:
        return False
    if has_flag(options, "--user") or has_flag(options, "--break-system-packages"):
        return True
    venv = a.ctx.env.get("VIRTUAL_ENV", "").rstrip("/")
    if "/" in cmd.name:
        path = a._norm(cmd.name, cmd.cwd)
        if path is None:
            return True
        if venv and path.startswith(venv + "/"):
            return False
        system = ("/usr/", "/bin/", "/sbin/", a.home + "/.local/")
        return path.startswith(system)
    if not venv:
        return True
    resolved = shutil.which(cmd.name, path=a.ctx.env.get("PATH"))
    return not (resolved and posixpath.normpath(resolved).startswith(venv + "/"))


def _kill_critical(cmd: _Cmd) -> bool:
    if cmd.program != "kill" or not cmd.args:
        return False
    signal: Word = None
    pids: list[Word] = []
    i = 0
    args = cmd.args
    while i < len(args):
        x = args[i]
        if x in ("-s", "-n", "--signal"):
            signal = args[i + 1] if i + 1 < len(args) else None
            i += 2
            continue
        if x == "--":
            pids += args[i + 1 :]
            break
        if x is not None and x.startswith("-") and signal is None and not pids:
            signal = x[1:]
        else:
            pids.append(x)
        i += 1
    if signal is None or signal.upper().removeprefix("SIG") not in ("KILL", "9"):
        return False
    return any(p is not None and (p in ("0", "1") or p.startswith("-")) for p in pids)


def _ai_issues(
    cmd: _Cmd,
    allow_by_prog: Mapping[str, tuple[CommandPattern, ...]],
    deny_by_prog: Mapping[str, tuple[CommandPattern, ...]],
) -> list[str]:
    prog = cmd.program
    if prog is None:
        return []
    out: list[str] = []
    if cmd.wrappers and not cmd.privileged:  # privilege already has its own reason
        out.append(f"runs through `{cmd.wrappers[0]}`")
    if cmd.assignments:
        out.append("sets environment variables for the command")
    deny = deny_by_prog.get(prog, ())
    allow = allow_by_prog.get(prog, ())
    if not deny and not allow:
        out.append(f"`{prog}` is not on the read-only list")
        return out
    positionals, options = split_args(cmd.args)
    denied = next((d for d in deny if matches_anywhere_parts(d, positionals, options)), None)
    if denied is not None:
        out.append(f"`{denied.raw}` {denied.why or 'is not read-only'}")
    elif not any(matches_leading_parts(p, positionals, options) for p in allow):
        out.append(f"`{prog}` is not on the read-only list")
    return out


def _dedupe(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(items))


def validate(
    command: str, origin: Origin, ctx: SecurityContext, ai_risk_hint: bool = False
) -> ValidationResult:
    """The policy verdict for running `command` as a shell command. Final: nothing lowers it.

    `ai_risk_hint` (e.g. Jev judging the command destructive) can only raise allow → confirm.
    """
    if origin not in ("user", "ai"):
        raise ValueError(f"unknown origin {origin!r}")
    cfg = ctx.config
    a = _Analysis(ctx)
    findings: list[tuple[Verdict, str]] = []

    def add(verdict: Verdict, reasons: Sequence[str]) -> None:
        findings.extend((verdict, r) for r in reasons)

    if not command.strip():
        add(Verdict.BLOCK if origin == "ai" else Verdict.ALLOW, ["empty command"])

    if CONTROL_CHARS.search(command):
        add(
            Verdict.BLOCK if origin == "ai" else Verdict.CONFIRM,
            ["contains invisible control characters"],
        )

    if cfg.extra_blocked_patterns:
        add(
            Verdict.BLOCK,
            [
                f"matches blocked pattern `{p.pattern}`"
                for p in _compiled_regexes(tuple(cfg.extra_blocked_patterns))
                if p.search(command)
            ],
        )

    parse_ok = a.walk_text(command) if command.strip() else True
    if not parse_ok:
        scan_fallback(a, command)
        add(
            Verdict.BLOCK if origin == "ai" else Verdict.CONFIRM,
            ["the command could not be fully parsed; check it carefully"],
        )

    add(Verdict.BLOCK, a.blocks)
    for cmd in a.commands:
        add(Verdict.BLOCK, _hard_blocks(a, cmd))
    add(Verdict.BLOCK if origin == "ai" else Verdict.CONFIRM, a.dynamic)

    user_rules = _rules_by_program(tuple(cfg.user_confirm))
    for cmd in a.commands:
        add(Verdict.CONFIRM, _confirms(a, cmd, user_rules, origin))

    if origin == "ai":
        allow = _rules_by_program(tuple(cfg.ai_readonly))
        deny = _rules_by_program(tuple(cfg.ai_readonly_deny))
        add(Verdict.CONFIRM, a.ai_issues)
        add(
            Verdict.CONFIRM,
            [f"writes to {t or 'a computed path'}" for t in a.write_redirects if t != "/dev/null"],
        )
        for cmd in a.commands:
            add(Verdict.CONFIRM, _ai_issues(cmd, allow, deny))

    verdict = max((v for v, _ in findings), key=_RANK.__getitem__, default=Verdict.ALLOW)
    if ai_risk_hint and verdict is Verdict.ALLOW:
        verdict = Verdict.CONFIRM
        findings.append((Verdict.CONFIRM, "the AI flagged this command as possibly risky"))
    ordered = sorted((f for f in findings if f[0] is not Verdict.ALLOW), key=lambda f: -_RANK[f[0]])
    return ValidationResult(
        command=command,
        origin=origin,
        verdict=verdict,
        reasons=_dedupe([r for _, r in ordered]),
        commands=[
            ParsedCommand(
                program=c.program,
                argv=list(c.display),
                wrappers=list(c.wrappers),
                privileged=c.privileged,
                dynamic=c.dynamic,
            )
            for c in a.commands
        ],
        privileged=any(c.privileged for c in a.commands),
        parse_ok=parse_ok,
    )
