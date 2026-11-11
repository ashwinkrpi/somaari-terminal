"""Output kinds and prompt text shared by the front ends (GUI and CLI). No GUI imports."""

from __future__ import annotations

import getpass
import re
import socket
from enum import StrEnum
from pathlib import Path


class OutputKind(StrEnum):
    STDOUT = "stdout"
    STDERR = "stderr"
    SYSTEM = "system"  # notes, [AI] decisions, choosers (grey)
    WARNING = "warning"  # degraded but usable: AI routing unavailable, no generator (amber)
    AI = "ai"
    PROMPT = "prompt"


def current_user() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "user"


def current_host() -> str:
    return socket.gethostname().split(".")[0] or "localhost"


def display_path(path: Path, home: Path) -> str:
    """The path with the home directory shown as ~ (like bash's \\w)."""
    if home != Path(home.anchor):
        try:
            rel = path.relative_to(home)
        except ValueError:
            pass
        else:
            return "~" if rel == Path(".") else f"~/{rel.as_posix()}"
    return str(path)


def format_prompt(user: str, host: str, cwd: Path, home: Path) -> str:
    """`user@host:~/path $`, with the home dir shown as ~ (like bash's \\u@\\h:\\w)."""
    return f"{user}@{host}:{display_path(cwd, home)} $"


ORIGIN_LABELS = {"user": "Typed by you", "ai": "Proposed by AI"}
_INVISIBLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏ -‮⁠-⁤﻿]")


def visible_command(command: str) -> str:
    """The command with control and invisible characters shown as escapes, so what you read
    is what runs."""
    return _INVISIBLE.sub(lambda m: f"\\u{ord(m.group()):04x}", command)
