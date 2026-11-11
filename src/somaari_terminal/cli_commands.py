"""CLI-only commands: what the GUI does with its side panel, dialogs and status bar.

`fav` (Favourites panel), `!N` (History panel recall), `config` (Settings dialog), `status`
(status bar), and a short "GUI only" answer for things that exist only in the window. They
print plain lines: no pickers, no full-screen lists. None of them runs a shell command: `fav
run` and `!N` only put the command on the line, so it still goes through the router and
security.validate when the user sends it. Favourites and history use the same files as the GUI.
No GUI imports.
"""

from __future__ import annotations

import re
import shlex
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from somaari_terminal import config as config_mod
from somaari_terminal.ai.jev_client import jev_available
from somaari_terminal.config import (
    SETTINGS_KEYS,
    ConfigError,
    app_paths,
    format_value,
    parse_value,
    save_user_settings,
)
from somaari_terminal.controller import AiStatus, GenStatus
from somaari_terminal.favourites import FavouriteError
from somaari_terminal.output import OutputKind, display_path

if TYPE_CHECKING:
    from somaari_terminal.cli import Cli

RECALL_RE = re.compile(r"!(\d+)")
FALLBACK_EDITORS = ("nano", "vi")
_NAME_RE = re.compile(r"""--name(?:=|\s+)(?:"([^"]*)"|'([^']*)'|(\S+))\s*(.*)""", re.DOTALL)

FAV_USAGE = """\
fav                          list favourites
fav add [--name NAME] [CMD]  keep CMD (no CMD = the last command run)
fav run N|NAME               put it on the line, to edit or run
fav rm N                     remove (asks first)
fav mv N up|down             move
fav rename N NAME            name it (no NAME = clear the name)"""

CONFIG_USAGE = """\
config                 show the settings and their values
config get KEY         one value, e.g. config get ui.timestamps
config set KEY VALUE   change one, e.g. config set ui.timestamps true
config edit            open your config file in $EDITOR"""

GUI_ONLY = {
    "settings": "GUI only — here, use `config` (config set KEY VALUE, config edit)",
    "panel": "GUI only — here, use `fav` for favourites and `history` or Ctrl+R for history",
    "favourites": "GUI only — here, use `fav`",
    "theme": "GUI only — the prompt uses your terminal's own colours (NO_COLOR=1 turns them off)",
}

CLI_HELP_TEXT = """\
Version, developer and debug info: `about` (`about copy` sends the debug info to your clipboard).
somaari-terminal builtins:
  cd [dir|-|~]      change directory (no argument = home, - = previous)
  pwd               print the current directory
  export [NAME=val] set session environment variables (no argument = list them)
  unset NAME        remove session environment variables
  history [N]       show command history (last N entries); !N puts entry N on the line
  clear             clear the screen
  exit              leave (also Ctrl+D on an empty line)
  help              this text
  about [copy]      version, developer and debug info
Command-line mode only:
  fav               favourites: fav add | run N | rm N | mv N up|down | rename N NAME
  config            settings: config get KEY | set KEY VALUE | edit
  status            Jev, the AI generator, Ollama and the current folder
Also understood:
  https://github.com, docs.python.org/3   open in the browser (no display: the URL is shown)
  ~/Downloads, report.pdf                 open with the default app (no display: the path is shown)
  search raspberry pi, ? gpio pins        web search (also `search for`, `google`, `look up`)
  how much disk is free?                  the AI proposes a command; it is checked before it runs
Shell commands run here; while one runs, what you type goes to it (sudo asks for its password
there). Full-screen programs (htop, vim, less, …) take over this terminal until they exit.
Keys: Enter run · Up/Down history · Ctrl+R search history · Tab complete
      Ctrl+C stop the command or the AI wait (at the prompt: clear the line) · Ctrl+D leave
      Choices are numbered: type the number, or Enter to cancel.
Every key: docs/KEYBOARD-SHORTCUTS.md"""


def install(cli: Cli) -> None:
    """Register the CLI-only commands and the CLI's own help text."""
    cli.commands.update(fav=fav, config=config, status=status)
    cli.single_words.update({word: _gui_only for word in GUI_ONLY})
    cli.ctl.help_text = CLI_HELP_TEXT


def _err(cli: Cli, text: str) -> None:
    cli.show_line(text, OutputKind.STDERR)


def _note(cli: Cli, text: str) -> None:
    cli.show_line(text, OutputKind.SYSTEM)


def _gui_only(cli: Cli, args: list[str], line: str) -> None:
    _note(cli, GUI_ONLY[line.split()[0]])


# --- history ---------------------------------------------------------------------------------


def recall(cli: Cli, line: str) -> bool:
    """`!N`: entry N of `history` goes on the line to edit. It is never run from here."""
    match = RECALL_RE.fullmatch(line.strip())
    if match is None:
        return False
    entries, number = cli.recall_history(), int(match.group(1))
    if 1 <= number <= len(entries):
        cli.set_input(entries[number - 1])
    else:
        _err(cli, f"!{number}: no such history entry (see `history`)")
    return True


# --- favourites ------------------------------------------------------------------------------


def _fav_index(cli: Cli, text: str, by_name: bool = False) -> int | None:
    """The 0-based index for `N` (or a name/command, when allowed); None after an error line."""
    items = cli.ctl.favourites.items
    if text.isdigit():
        if 1 <= int(text) <= len(items):
            return int(text) - 1
        _err(cli, f"fav: no favourite {text} (there are {len(items)})")
        return None
    if by_name:
        wanted = text.casefold()
        for i, item in enumerate(items):
            if wanted in (item.name.casefold(), item.command.casefold()):
                return i
        _err(cli, f"fav: no favourite named {text!r}")
        return None
    _err(cli, f"fav: {text!r} is not a number (see `fav`)")
    return None


def _fav_list(cli: Cli) -> None:
    items = cli.ctl.favourites.items
    if not items:
        _note(cli, "no favourites yet — `fav add` keeps the last command you ran")
        return
    width = len(str(len(items)))
    for number, item in enumerate(items, 1):
        label = f"{item.name} — {item.command}" if item.name else item.command
        cli.show_line(f"{number:>{width}}) {label}")


def _fav_add(cli: Cli, rest: str) -> None:
    name = ""
    match = _NAME_RE.fullmatch(rest)
    if match is not None:
        name = match.group(1) or match.group(2) or match.group(3) or ""
        rest = match.group(4)
    command = rest.strip()
    if not command:
        ran = cli.ctl.shell_entries
        if not ran:
            _err(cli, "fav add: no command has run yet — use `fav add COMMAND`")
            return
        command = ran[-1]
    added = cli.ctl.favourites.add(command, name)
    cli.ctl.save_favourites()
    _note(cli, f"added favourite {len(cli.ctl.favourites.items)}: {added.label}")


def fav(cli: Cli, args: list[str], line: str) -> None:
    store = cli.ctl.favourites
    store.load()  # the window may have changed the file since
    action = args[0] if args else ""
    try:
        if not args:
            _fav_list(cli)
        elif action == "add":
            _fav_add(cli, line.split(None, 2)[2] if len(args) > 1 else "")
        elif action == "run" and len(args) >= 2:
            index = _fav_index(cli, " ".join(args[1:]), by_name=True)
            if index is not None:
                cli.set_input(store.items[index].command)  # on the line, never run from here
        elif action == "rm" and len(args) == 2:
            index = _fav_index(cli, args[1])
            if index is None:
                return
            label = store.items[index].label
            if cli.ask(f"Remove favourite “{label}”? [y/N] ").strip().lower() in ("y", "yes"):
                store.remove(index)
                cli.ctl.save_favourites()
                _note(cli, "removed")
            else:
                _note(cli, "kept")
        elif action == "mv" and len(args) == 3 and args[2] in ("up", "down"):
            index = _fav_index(cli, args[1])
            if index is None:
                return
            new = store.move(index, -1 if args[2] == "up" else 1)
            if new == index:
                _note(cli, f"already at the {'top' if args[2] == 'up' else 'bottom'}")
                return
            cli.ctl.save_favourites()
            _fav_list(cli)
        elif action == "rename" and len(args) >= 2:
            index = _fav_index(cli, args[1])
            if index is None:
                return
            renamed = store.update(index, store.items[index].command, " ".join(args[2:]))
            cli.ctl.save_favourites()
            _note(cli, f"favourite {index + 1}: {renamed.label}")
        else:
            for text in FAV_USAGE.splitlines():
                cli.show_line(
                    text, OutputKind.SYSTEM if action in ("help", "-h") else OutputKind.STDERR
                )
    except FavouriteError as e:
        _err(cli, f"fav: {e}")


# --- settings --------------------------------------------------------------------------------


def _lookup(cli: Cli, key: str) -> tuple[bool, Any]:
    data: Any = cli.config.model_dump()
    for part in key.split("."):
        if not isinstance(data, dict) or part not in data:
            return False, None
        data = data[part]
    return True, data


def _config_show(cli: Cli) -> None:
    width = max(len(k) for k in SETTINGS_KEYS)
    for key in SETTINGS_KEYS:
        cli.show_line(f"{key:<{width}}  {format_value(_lookup(cli, key)[1])}")
    where = display_path(app_paths().config_file, Path.home())
    _note(cli, f"change one with `config set KEY VALUE`; every key: `config edit` ({where})")


def _apply(cli: Cli, cfg: config_mod.AppConfig) -> None:
    cli.ctl.apply_config(cfg)
    where = display_path(app_paths().config_file, Path.home())
    _note(cli, f"settings saved to {where}")


def _config_edit(cli: Cli) -> None:
    if cli.stdin_fd is None:
        _err(cli, "config edit needs an interactive terminal")
        return
    wanted = cli.env.get("VISUAL") or cli.env.get("EDITOR") or ""
    try:
        argv = shlex.split(wanted)
    except ValueError:
        argv = []
    if not argv or not shutil.which(argv[0]):
        argv = next(([e] for e in FALLBACK_EDITORS if shutil.which(e)), [])
    if not argv:
        _err(cli, "config edit: no editor found — set $EDITOR, or use `config set KEY VALUE`")
        return
    path = app_paths().config_file
    before = path.read_bytes() if path.is_file() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    if before is None:
        path.write_text(config_mod.USER_FILE_HEADER, encoding="utf-8")
    try:
        cli.run_on_tty([*argv, str(path)])
    except OSError as e:
        _err(cli, f"config edit: cannot start {argv[0]}: {e.strerror}")
        return
    try:
        cfg = config_mod.load_config()
    except ConfigError as e:
        # A bad edit: keep the old file, so the next start still works.
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)
        _err(cli, str(e))
        _err(cli, "not saved — the old file was kept")
        return
    config_mod.get_config.cache_clear()
    _apply(cli, cfg)


def config(cli: Cli, args: list[str], line: str) -> None:
    action = args[0] if args else ""
    if not args:
        _config_show(cli)
    elif action == "get" and len(args) == 2:
        found, value = _lookup(cli, args[1])
        if found:
            cli.show_line(f"{args[1]} = {format_value(value)}")
        else:
            _err(cli, f"config: unknown key {args[1]}")
    elif action == "set" and len(args) >= 3:
        key = args[1]
        if not _lookup(cli, key)[0]:
            _err(cli, f"config: unknown key {key}")
            return
        value = parse_value(line.split(None, 3)[3].strip())
        try:
            cfg = save_user_settings({key: value})
        except ConfigError as e:
            _err(cli, str(e))  # nothing was written
            return
        _apply(cli, cfg)
        cli.show_line(f"{key} = {format_value(_lookup(cli, key)[1])}")
    elif action == "edit" and len(args) == 1:
        _config_edit(cli)
    else:
        for text in CONFIG_USAGE.splitlines():
            cli.show_line(
                text, OutputKind.SYSTEM if action in ("help", "-h") else OutputKind.STDERR
            )


# --- status ----------------------------------------------------------------------------------


def status(cli: Cli, args: list[str], line: str) -> None:
    """The status bar, on demand. Cloud services are never pinged; Ollama only if enabled."""
    ctl = cli.ctl
    ok, _reason = jev_available(ctl.config)
    if not ok:
        ctl.ai_status = ctl._initial_ai_status()  # no key / switched off
    elif ctl.ai_status is AiStatus.OFF or (
        ctl.ai_status is AiStatus.OFFLINE and not ctl.jev_called
    ):
        ctl.ai_status = AiStatus.READY  # the key is there now; not called yet
    if ctl.generator_status in (GenStatus.NONE, GenStatus.READY, GenStatus.CHECKING):
        ctl._init_generator_status(notify=False)
    ctl.check_ollama()  # inline here; nothing happens when Ollama is off
    cli.show_line(f"AI: {ctl.ai_status.value}")
    cli.show_line(f"Generator: {ctl.generator_status}")
    cli.show_line(ctl.ollama_text)
    cli.show_line(f"Folder: {display_path(ctl.session.cwd, Path.home())}")
