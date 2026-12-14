"""Deterministic routing: decide what typed text means without any AI.

detect() tries, in order: builtins → URL → existing path → web search → application → shell.
None means "can't tell" (Jev handles it). Fast and local: only stat(), which()
and at most one directory listing of cwd/home — no network, no recursive scans.
"""

from __future__ import annotations

import functools
import os
import re
import shlex
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from somaari_terminal.builtins import BUILTINS
from somaari_terminal.config import AppConfig
from somaari_terminal.models import Intent, RouteDecision
from somaari_terminal.openers import AppRegistry, Which, is_web_url

OPEN_VERBS = frozenset({"open", "show", "visit"})
LAUNCH_VERBS = frozenset({"open", "launch", "start"})
VERBS = OPEN_VERBS | LAUNCH_VERBS


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Common TLDs only. Deliberately excludes TLDs that are also file extensions (md, py, sh, so, rs,
# pl, zip, mov, …) so `README.md` or `setup.py` is never taken for a website.
KNOWN_TLDS = _words(
    """
    com org net io dev ai app co uk de fr in edu gov info me tv us ca au jp cn ru nl eu ch se no
    es it br nz za ie at be dk fi pt cz gr hu ro sg hk kr tw mx ar cl xyz tech site online cloud
    page blog news shop store gg fm ly biz wiki social cc ac
    """
)

_DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?P<tld>[a-z]{2,24})\.?(?::\d{1,5})?(?:[/?#]\S*)?$",
    re.IGNORECASE,
)
_LOCALHOST_RE = re.compile(r"^localhost(?::\d{1,5}(?:[/?#]\S*)?|[/?#]\S*)$", re.IGNORECASE)
_IPV4_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?::\d{1,5})?(?:[/?#]\S*)?$")
_IPV4_PORT_OR_PATH_RE = re.compile(r"^[\d.]+(?::\d{1,5}|[/?#])")
_ENV_RE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,5}$")
_HTTP_SCHEME_RE = re.compile(r"^https?://", re.IGNORECASE)

# Words the shell would run but that aren't on PATH.
SHELL_KEYWORDS = _words(
    """
    for while until if case select function [[ { ( source . type command builtin declare local
    set shopt ulimit umask wait jobs trap exec read let alias hash times true false
    """
)
WRAPPERS = _words("sudo doas nohup nice time env command exec")
# Programs whose arguments are free text: never second-guessed as prose.
FREE_TEXT_COMMANDS = _words("echo printf notify-send logger figlet cowsay")
# Programs whose arguments are usually names (files, packages, patterns): allow longer word runs.
NAME_ARG_COMMANDS = _words(
    """
    mkdir touch rm rmdir cp mv ln cat ls chmod chown kill pkill killall which whereis man file
    stat du head tail wc sort uniq less more grep rg egrep fgrep
    """
)
SUBCOMMANDS: dict[str, frozenset[str]] = {
    "git": _words(
        "status log diff add commit push pull fetch clone checkout switch branch merge rebase "
        "stash show remote tag init reset restore rm mv blame config"
    ),
    "docker": _words(
        "ps run images pull push build exec logs stop start rm rmi compose inspect volume "
        "network system restart"
    ),
    "apt": _words("update upgrade install remove purge search show list autoremove"),
    "apt-get": _words("update upgrade install remove purge autoremove"),
    "pip": _words("install uninstall list show freeze download"),
    "pip3": _words("install uninstall list show freeze download"),
    "systemctl": _words("status start stop restart enable disable reload is-active daemon-reload"),
    "npm": _words("install run test start init ci"),
    "snap": _words("install remove list refresh find"),
    "flatpak": _words("install list run update uninstall"),
}
STOPWORDS = _words(
    """
    the what how why which where when who for about please some this that these those you and
    with from me my is are to of it all every any can could would should want
    """
)
_OPERATORS = frozenset({"|", "||", "&", "&&", ";", ";;", "|&", "(", ")", ">", ">>", "<", "<<"})
_SHELL_CHARS = frozenset("/.~*?=$:@,|&;<>()[]{}\\'\"`")


@dataclass
class DetectContext:
    cwd: Path
    env: Mapping[str, str]
    apps: AppRegistry
    search_prefixes: Sequence[str] = ()
    which_fn: Which | None = None  # None = shutil.which, looked up at call time

    def which(self, name: str) -> str | None:
        return (self.which_fn or shutil.which)(name)

    @property
    def home(self) -> Path:
        return Path(self.env.get("HOME") or Path.home())

    @classmethod
    def create(cls, cwd: Path, env: Mapping[str, str], cfg: AppConfig, apps: AppRegistry):
        return cls(cwd=cwd, env=env, apps=apps, search_prefixes=cfg.search.prefixes)


def detect(text: str, ctx: DetectContext) -> RouteDecision | None:
    text = text.strip()
    if not text:
        return None
    if text.split(maxsplit=1)[0] in BUILTINS:  # a. never steal builtins
        return _shell(text, "builtin")

    verb, rest = _split_verb(text)

    # b. URL: the whole input, or `open/visit X`, as one token.
    candidate = text if verb is None else (rest if verb in ("open", "visit") else None)
    if candidate and len(candidate.split()) == 1:
        url = _as_url(candidate, ctx)
        if url:
            return RouteDecision(
                intent=Intent.URL, source="detector", target=url, reason="looks like a URL"
            )

    # c. An existing file or folder.
    if verb is None or verb in ("open", "show"):
        decision = _path_decision(rest if verb else text, ctx, bare=verb is None)
        if decision:
            return decision

    # d. Web search prefix.
    query = search_query(text, ctx.search_prefixes)
    if query:
        return RouteDecision(
            intent=Intent.WEB_SEARCH, source="detector", search_query=query, reason="search prefix"
        )

    # e. Application: `open|launch|start X`, or a bare alias like `vs code`.
    app_name = rest if verb in LAUNCH_VERBS else (text if verb is None else None)
    if app_name:
        app = ctx.apps.find(app_name) if verb else ctx.apps.find_alias(app_name)
        if app:
            return RouteDecision(
                intent=Intent.APPLICATION,
                source="detector",
                application=app_name,
                reason=f"installed application {app.name}",
            )

    # f. Shell. `open X` that matched nothing must not fall through to /usr/bin/open.
    if verb is not None:
        return None
    return _shell_decision(text, ctx)


def _shell(command: str, reason: str) -> RouteDecision:
    # source="user": the command is exactly what was typed (security treats it as user origin).
    return RouteDecision(intent=Intent.SHELL, source="user", command=command, reason=reason)


def _split_verb(text: str) -> tuple[str | None, str]:
    parts = text.split(maxsplit=1)
    if len(parts) == 2 and parts[0].lower() in VERBS:
        return parts[0].lower(), parts[1].strip()
    return None, text


# --- URL ---------------------------------------------------------------------------------------


def _as_url(token: str, ctx: DetectContext) -> str | None:
    if _HTTP_SCHEME_RE.match(token):
        return token if is_web_url(token) else None
    if "://" in token or _exists(_expand(token, ctx)):  # other schemes; real paths win
        return None
    if _LOCALHOST_RE.match(token):
        return f"http://{token}"
    m = _IPV4_RE.match(token)
    if m and _IPV4_PORT_OR_PATH_RE.match(token):
        if all(int(octet) <= 255 for octet in m.groups()[:4]):
            return f"http://{token}"
        return None
    m = _DOMAIN_RE.match(token)
    if m and m.group("tld").lower() in KNOWN_TLDS:
        return f"https://{token}"
    return None


def find_url(text: str, ctx: DetectContext) -> str | None:
    """The first word of `text` that is a URL (for the chooser's "Open URL" option)."""
    for token in text.split():
        url = _as_url(token.strip("\"'<>()[],;"), ctx)
        if url:
            return url
    return None


def find_app(text: str, ctx: DetectContext) -> str | None:
    """An installed app `text` names: the words after a verb, the whole text, or one word.

    For the chooser's "Launch app" option. Uses the app index, so the first call may read the
    .desktop files if the startup warm-up has not finished.
    """
    _, rest = _split_verb(text.strip())
    names = [rest, text.strip(), *(w for w in rest.split() if len(w) >= 3)]
    for name in names:
        name = name.strip("?!.,")
        if name.lower() not in STOPWORDS and (app := ctx.apps.find(name)) is not None:
            return app.name
    return None


# --- paths -------------------------------------------------------------------------------------


def _unquote(arg: str) -> str:
    if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in "'\"":
        return arg[1:-1]
    return arg.replace("\\ ", " ")


def _expand(arg: str, ctx: DetectContext) -> Path:
    """~, $VAR and ${VAR} from the session env; relative to the session cwd."""
    arg = _unquote(arg.strip())
    if arg == "~" or arg.startswith("~/"):
        arg = str(ctx.home) + arg[1:]
    arg = _ENV_RE.sub(lambda m: ctx.env.get(m.group(1) or m.group(2), ""), arg)
    path = Path(arg)
    return Path(os.path.normpath(path if path.is_absolute() else ctx.cwd / path))


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:  # e.g. name too long
        return False


def _looks_like_path(arg: str) -> bool:
    arg = _unquote(arg)
    return "/" in arg or arg.startswith(("~", ".", "$")) or bool(_EXT_RE.search(arg))


def _case_insensitive_child(directory: Path, name: str) -> Path | None:
    wanted = name.lower()
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.lower() == wanted:
                    return directory / entry.name
    except OSError:
        pass
    return None


def _path_decision(arg: str, ctx: DetectContext, bare: bool) -> RouteDecision | None:
    if not arg:
        return None
    path = _expand(arg, ctx)
    if not _exists(path) and not bare and not _looks_like_path(arg):
        # `open downloads`: a single name in cwd or home, ignoring case.
        name = _unquote(arg)
        for base in (ctx.cwd, ctx.home):
            found = _case_insensitive_child(base, name)
            if found:
                path = found
                break
    if _exists(path):
        if bare:
            if path.is_file() and os.access(path, os.X_OK):
                return None  # ./script.sh: run it, don't open it
            first = arg.split(maxsplit=1)[0]
            if "/" not in first and ctx.which(first):
                return None  # a folder named `git` must not hijack `git`
        intent = Intent.DIRECTORY if path.is_dir() else Intent.FILE
        return RouteDecision(intent=intent, source="detector", target=str(path), reason="exists")
    if not bare and _looks_like_path(arg):
        return RouteDecision(
            intent=Intent.UNKNOWN, source="detector", reason=f"not found: {_unquote(arg)}"
        )
    return None


# --- web search --------------------------------------------------------------------------------


@functools.lru_cache(maxsize=32)
def _sorted_prefixes(prefixes: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted((p.strip().lower() for p in prefixes if p.strip()), key=len, reverse=True))


def search_query(text: str, prefixes: Sequence[str]) -> str | None:
    """The query after a search prefix (longest prefix wins), or None."""
    lowered = text.lower()
    for prefix in _sorted_prefixes(tuple(prefixes)):
        if not lowered.startswith(prefix):
            continue
        rest = text[len(prefix) :]
        if prefix[-1].isalnum() and rest and not rest[0].isspace():
            continue  # `searching`, `google.com`: not this prefix
        query = _unquote(rest.strip()).strip()
        if query:
            return query
    return None


# --- shell -------------------------------------------------------------------------------------


def _tokens(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=False, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:  # unbalanced quotes
        return text.split()


def _is_assignment(token: str) -> bool:
    name, sep, _ = token.partition("=")
    return bool(sep) and name.isidentifier()


def _shell_decision(text: str, ctx: DetectContext) -> RouteDecision | None:
    tokens = _tokens(text)
    while tokens and _is_assignment(tokens[0]):
        tokens = tokens[1:]
    while tokens and tokens[0] in WRAPPERS:
        tokens = tokens[1:]
        while tokens and (tokens[0].startswith("-") or tokens[0].isdigit()):
            tokens = tokens[1:]
        while tokens and _is_assignment(tokens[0]):
            tokens = tokens[1:]
    if not tokens:
        return _shell(text, "shell syntax") if text.split()[0] in WRAPPERS else None
    program = tokens[0]
    if not _is_program(program, ctx):
        return None
    name = os.path.basename(program)
    if name not in FREE_TEXT_COMMANDS and looks_like_prose(name, tokens[1:], ctx.cwd):
        return None
    return _shell(text, f"{name} is a command")


def _is_program(program: str, ctx: DetectContext) -> bool:
    if program in SHELL_KEYWORDS or program in BUILTINS:
        return True
    if "/" in program:  # ./script.sh, ~/bin/tool: relative to the session cwd, not ours
        path = _expand(program, ctx)
        return path.is_file() and os.access(path, os.X_OK)
    return ctx.which(program) is not None


def _shell_like(token: str, cwd: Path) -> bool:
    if token in _OPERATORS or token.startswith("-"):
        return True
    if any(c in _SHELL_CHARS for c in token) or any(c.isdigit() for c in token):
        return True
    if not token.isalpha():
        return True  # hyphenated names like hello-world, python3-venv
    if len(token) <= 2 and token.lower() not in STOPWORDS:
        return True
    return _exists(cwd / token)


def looks_like_prose(program: str, args: Sequence[str], cwd: Path) -> bool:
    """True when the arguments read like an English sentence rather than shell arguments.

    `find Raspberry Pi Python tutorials` → prose; `find . -name '*.py'` → shell.
    """
    if not args:
        return False
    last = args[-1]
    if last.endswith("?") and sum(c.isalpha() for c in last) >= 2:
        return True
    subcommands = SUBCOMMANDS.get(program, frozenset())
    has_subcommand = bool(args[0].lower() in subcommands)
    relaxed = has_subcommand or program in NAME_ARG_COMMANDS

    plain: list[str] = []
    run = longest_run = 0
    for i, token in enumerate(args):
        is_plain = not _shell_like(token, cwd) and not (i == 0 and has_subcommand)
        if is_plain:
            plain.append(token)
            run += 1
            longest_run = max(longest_run, run)
        else:
            run = 0

    if len(plain) >= 2 and any(w.lower() in STOPWORDS for w in plain):
        return True
    if relaxed:
        return False  # `apt install vim htop curl git`: names, not a sentence
    if len(plain) >= 3 and any(w.istitle() for w in plain):
        return True
    return longest_run >= 3
