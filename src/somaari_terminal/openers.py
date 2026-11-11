"""Open URLs, files, folders and applications, detached from the app. Linux-only (xdg-open, gio).

Nothing here waits for the launched program or reads its output. Nothing is run through a
shell. open_url only accepts http(s); open_path refuses executables so xdg-open never runs code.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

from somaari_terminal.config import ApplicationsConfig, BrowserConfig, SearchConfig

log = logging.getLogger(__name__)

XDG_OPEN = "xdg-open"
GIO = "gio"

Which = Callable[[str], str | None]


def _find(which: Which | None, name: str) -> str | None:
    """PATH lookup; `which` is injectable for tests, else shutil.which (looked up per call)."""
    return (which or shutil.which)(name)


class OpenerError(Exception):
    """User-facing: the thing can't be opened (not installed, not found, not allowed)."""


_spawned: list[subprocess.Popen] = []


def spawn_detached(argv: Sequence[str], cwd: Path, env: Mapping[str, str]) -> None:
    """Start argv in its own session with no stdio; never waits. Raises OpenerError on failure."""
    _spawned[:] = [p for p in _spawned if p.poll() is None]  # reap earlier launches
    try:
        # argv list, no shell=True; every caller builds argv from resolved programs.
        proc = subprocess.Popen(  # noqa: S603
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        raise OpenerError(f"cannot start {argv[0]}: {e.strerror}") from e
    _spawned.append(proc)
    log.info("launched %s", argv[0])


# --- Clipboard (CLI only; the GUI uses QClipboard) --------------------------------------------

# (program args, display variable it needs or None). First one installed and usable wins.
_CLIPBOARD_TOOLS: tuple[tuple[tuple[str, ...], str | None], ...] = (
    (("wl-copy",), "WAYLAND_DISPLAY"),
    (("xclip", "-selection", "clipboard"), "DISPLAY"),
    (("pbcopy",), None),
    (("clip.exe",), None),
)


def copy_to_clipboard(
    text: str, env: Mapping[str, str] | None = None, which: Which | None = None
) -> str | None:
    """Copy text with the first available clipboard tool; its name, or None if none worked."""
    env = os.environ if env is None else env
    for argv, display in _CLIPBOARD_TOOLS:
        if display and not env.get(display):
            continue
        program = _find(which, argv[0])
        if not program:
            continue
        try:
            # argv list, no shell; xclip/wl-copy fork to keep the selection, so no output pipes.
            subprocess.run(  # noqa: S603
                [program, *argv[1:]],
                input=text.encode(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=dict(env),
                timeout=5,
                check=True,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        return argv[0]
    return None


OSC52_MAX_BYTES = 74_000  # base64 payload cap many terminals apply (xterm: 100 000 total)


def osc52(text: str) -> str | None:
    """The escape sequence that asks the user's own terminal to copy `text` (works over SSH).

    None when the text is too long for terminals to accept. Some terminals ignore it.
    """
    payload = base64.b64encode(text.encode()).decode("ascii")
    if len(payload) > OSC52_MAX_BYTES:
        return None
    return f"\x1b]52;c;{payload}\x07"


# --- URLs and search ---------------------------------------------------------------------------


def is_web_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def browser_argv(url: str, cfg: BrowserConfig, which: Which | None = None) -> list[str]:
    """Configured browser if installed, else xdg-open, else the first installed fallback."""
    candidates = [cfg.command] if cfg.command else []
    candidates += [XDG_OPEN, *cfg.fallbacks]
    for name in candidates:
        path = _find(which, name)
        if path:
            return [path, url]
    raise OpenerError("no browser found: install xdg-utils or set browser.command in config")


def open_url(
    url: str, cfg: BrowserConfig, cwd: Path, env: Mapping[str, str], which: Which | None = None
) -> None:
    if not is_web_url(url):
        raise OpenerError(f"only http(s) URLs can be opened: {url}")
    spawn_detached(browser_argv(url, cfg, which), cwd, env)


def search_url(query: str, cfg: SearchConfig) -> str:
    return cfg.engines[cfg.engine].format(query=quote_plus(query))


def web_search(
    query: str,
    search: SearchConfig,
    browser: BrowserConfig,
    cwd: Path,
    env: Mapping[str, str],
    which: Which | None = None,
) -> str:
    """Open a web search for query; returns the URL opened."""
    url = search_url(query, search)
    open_url(url, browser, cwd, env, which)
    return url


# --- files and folders -------------------------------------------------------------------------


def open_path(path: Path, cwd: Path, env: Mapping[str, str], which: Which | None = None) -> None:
    """Open a file or folder with its default application (xdg-open)."""
    if not path.exists():
        raise OpenerError(f"not found: {path}")
    if path.is_file() and (os.access(path, os.X_OK) or path.suffix == ".desktop"):
        # xdg-open may run executables/.desktop launchers; running things is the shell's job.
        raise OpenerError(f"won't open executable {path.name} — run it in the shell instead")
    opener = _find(which, XDG_OPEN)
    if not opener:
        raise OpenerError("xdg-open not found: install xdg-utils")
    spawn_detached([opener, str(path)], cwd, env)


# --- applications ------------------------------------------------------------------------------


@dataclass(frozen=True)
class AppEntry:
    name: str  # what to show the user
    command: tuple[str, ...] | None = None  # alias: argv to run
    desktop_file: Path | None = None  # desktop entry: launched with `gio launch`


def default_data_dirs() -> list[Path]:
    """XDG data dirs, user first (honours XDG_DATA_HOME / XDG_DATA_DIRS)."""
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [Path(home), *(Path(d) for d in system.split(":") if d)]


def _parse_desktop_entry(path: Path) -> dict[str, str]:
    entry: dict[str, str] = {}
    in_group = False
    with contextlib.suppress(OSError, UnicodeDecodeError):
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line.startswith("["):
                if in_group:
                    break  # only the [Desktop Entry] group matters
                in_group = line == "[Desktop Entry]"
            elif in_group and "=" in line and not line.startswith("#"):
                key, _, value = line.partition("=")
                entry.setdefault(key.strip(), value.strip())  # Name[de]= keys stay separate
    return entry


def _exec_program(exec_line: str) -> str | None:
    try:
        words = shlex.split(exec_line)
    except ValueError:
        return None
    # Skip `env` and VAR=value prefixes: Exec=env FOO=1 /usr/bin/app %U
    while words and (words[0] == "env" or "=" in words[0]):
        words = words[1:]
    return words[0] if words else None


def _desktop_usable(entry: dict[str, str], which: Which | None) -> bool:
    if entry.get("Type", "Application") != "Application":
        return False
    if any(entry.get(k, "").lower() == "true" for k in ("Hidden", "NoDisplay", "Terminal")):
        return False
    program = entry.get("TryExec") or _exec_program(entry.get("Exec", ""))
    return bool(program and _find(which, program))


class AppRegistry:
    """Apps the user can name: config aliases first, then installed .desktop entries."""

    def __init__(
        self,
        aliases: Mapping[str, str],
        data_dirs: Iterable[Path] | None = None,
        which: Which | None = None,
    ):
        self._aliases = {" ".join(k.lower().split()): v for k, v in aliases.items()}
        self._data_dirs = list(data_dirs) if data_dirs is not None else None
        self._which = which
        self._index: tuple[dict[str, AppEntry], dict[str, AppEntry]] | None = None

    @classmethod
    def from_config(cls, cfg: ApplicationsConfig) -> AppRegistry:
        return cls(cfg.aliases)

    def _build_index(self) -> tuple[dict[str, AppEntry], dict[str, AppEntry]]:
        """(exact: Name/file id -> app, short: first word -> app when only one app has it)."""
        exact: dict[str, AppEntry] = {}
        short: dict[str, dict[str, AppEntry]] = {}
        dirs = self._data_dirs if self._data_dirs is not None else default_data_dirs()
        for data_dir in dirs:
            apps = data_dir / "applications"
            try:
                files = sorted(apps.glob("*.desktop"))  # one directory, not recursive
            except OSError:
                continue
            for path in files:
                entry = _parse_desktop_entry(path)
                if not entry.get("Name") or not _desktop_usable(entry, self._which):
                    continue
                app = AppEntry(name=entry["Name"], desktop_file=path)
                for key in (entry["Name"].lower(), path.stem.lower()):
                    exact.setdefault(key, app)  # user dir first wins
                # "brave" -> "Brave Web Browser" (id brave-browser); two ids, one Name is fine.
                for word in (entry["Name"].split()[0], re.split(r"[-.]", path.stem)[0]):
                    short.setdefault(word.lower(), {}).setdefault(entry["Name"], app)
        unique = {
            k: next(iter(v.values())) for k, v in short.items() if len(v) == 1 and len(k) >= 3
        }
        return exact, unique

    def warm(self) -> tuple[dict[str, AppEntry], dict[str, AppEntry]]:
        """Build the .desktop index now (call off the GUI thread; first build reads ~100 files)."""
        if self._index is None:
            self._index = self._build_index()
        return self._index

    def find_alias(self, name: str) -> AppEntry | None:
        """A config alias whose command is installed (no .desktop lookup)."""
        command = self._aliases.get(" ".join(name.lower().split()))
        if not command:
            return None
        argv = shlex.split(command)
        if argv and _find(self._which, argv[0]):
            return AppEntry(name=name.strip(), command=tuple(argv))
        return None

    def installed_aliases(self) -> list[str]:
        """Config alias names whose command is installed, sorted (no .desktop scan)."""
        return sorted(name for name in self._aliases if self.find_alias(name))

    def list_apps(self) -> list[AppEntry]:
        """Every app `find()` can launch: installed aliases, then .desktop entries, by name.

        Call off the GUI thread (builds the .desktop index on first use).
        """
        apps = [app for name in sorted(self._aliases) if (app := self.find_alias(name))]
        exact, _ = self.warm()
        seen: set[Path] = set()
        desktop = []
        for app in exact.values():
            if app.desktop_file and app.desktop_file not in seen:
                seen.add(app.desktop_file)
                desktop.append(app)
        return apps + sorted(desktop, key=lambda a: a.name.lower())

    def find(self, name: str) -> AppEntry | None:
        """Alias first, then an installed .desktop entry by Name= or file id (case-insensitive)."""
        key = " ".join(name.lower().split())
        if not key:
            return None
        if key in self._aliases:
            return self.find_alias(name)
        exact, short = self.warm()
        return exact.get(key) or short.get(key)


def launch_app(
    app: AppEntry, cwd: Path, env: Mapping[str, str], which: Which | None = None
) -> None:
    if app.command:
        program = _find(which, app.command[0])
        if not program:
            raise OpenerError(f"{app.name} is not installed ({app.command[0]})")
        spawn_detached([program, *app.command[1:]], cwd, env)
    elif app.desktop_file:
        gio = _find(which, GIO)
        if not gio:
            raise OpenerError("gio not found: install libglib2.0-bin")
        spawn_detached([gio, "launch", str(app.desktop_file)], cwd, env)
    else:
        raise OpenerError(f"{app.name} has nothing to launch")
