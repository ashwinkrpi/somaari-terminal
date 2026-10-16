"""Per-window shell session state: working directory and environment for launched commands."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

# The app's own API keys (loaded from .env in later stages) never reach child processes.
PRIVATE_ENV_KEYS = frozenset({"TYPESAFE_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"})

# The output view is not a full terminal: no pager (it would wait for keys forever) and
# a plain TERM so programs stick to the basic colours the view understands.
SESSION_ENV_OVERRIDES = {
    "TERM": "xterm",
    "PAGER": "cat",
    "GIT_PAGER": "cat",
    "SYSTEMD_PAGER": "cat",
}
SESSION_ENV_DROP = frozenset({"COLORTERM"})

# Per-user bin dirs that Debian's ~/.profile puts on PATH. A desktop session that never read
# ~/.profile (seen on Twister OS/XFCE) leaves them out, so tools installed there (uv, pipx, ...)
# would be "command not found" when launched from the menu. Added only if they exist.
USER_BIN_DIRS = ("bin", ".local/bin")


def _with_user_bins(path: str, home: str) -> str:
    parts = [p for p in path.split(os.pathsep) if p]
    for name in USER_BIN_DIRS:
        d = os.path.join(home, name)
        if d not in parts and os.path.isdir(d):
            parts.insert(0, d)
    return os.pathsep.join(parts)


def session_env(base: Mapping[str, str]) -> dict[str, str]:
    env = {k: v for k, v in base.items() if k not in PRIVATE_ENV_KEYS and k not in SESSION_ENV_DROP}
    env.update(SESSION_ENV_OVERRIDES)
    home = env.get("HOME") or str(Path.home())
    env["PATH"] = _with_user_bins(env.get("PATH") or os.defpath, home)
    return env


def _start_dir() -> Path:
    try:
        cwd = Path.cwd()
    except FileNotFoundError:  # launched from a directory that was since deleted
        return Path.home()
    return cwd if cwd.is_dir() else Path.home()


@dataclass
class Session:
    cwd: Path
    env: dict[str, str] = field(default_factory=dict)
    oldpwd: Path | None = None

    @classmethod
    def create(cls, cwd: Path | None = None, base_env: Mapping[str, str] | None = None) -> Session:
        start = cwd or _start_dir()
        env = session_env(os.environ if base_env is None else base_env)
        env["PWD"] = str(start)
        env.pop("OLDPWD", None)
        return cls(cwd=start, env=env)

    def change_dir(self, new: Path) -> None:
        self.oldpwd, self.cwd = self.cwd, new
        self.env["OLDPWD"] = str(self.oldpwd)
        self.env["PWD"] = str(new)
