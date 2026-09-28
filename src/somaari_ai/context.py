"""What AI services are told: small, named, relevant fields only.

Jev gets a state (docs.typesafe.ai/concepts/state); the command generator gets a GenContext.
Privacy: the working directory goes out as its folder name only, unless privacy.share_paths.
Never environment variables or command output. Stage 9 adds recent turns.
"""

from __future__ import annotations

import functools
import platform
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from somaari_ai.ai.generator import GenContext, cap
from somaari_ai.candidates import Candidate
from somaari_ai.config import AppConfig
from somaari_ai.openers import AppRegistry
from somaari_ai.redact import redact_text

MAX_APPS = 30


@functools.cache
def os_name() -> str:
    try:
        info = platform.freedesktop_os_release()
    except OSError:
        return platform.system() or "Linux"
    return info.get("PRETTY_NAME") or info.get("NAME") or "Linux"


def desktop_name(env: Mapping[str, str]) -> str:
    return env.get("XDG_CURRENT_DESKTOP") or env.get("DESKTOP_SESSION") or "unknown"


def folder_label(cwd: Path, cfg: AppConfig) -> str:
    if cfg.privacy.share_paths:
        return str(cwd)
    return cwd.name or "/"  # "/" has no name


def build_jev_state(
    text: str, cwd: Path, env: Mapping[str, str], cfg: AppConfig, apps: AppRegistry
) -> dict[str, Any]:
    """The routing request's state. Call off the GUI thread (checks installed apps)."""
    return {
        "request": text.strip(),
        "system": {"os": os_name(), "desktop": desktop_name(env)},
        "current_folder": folder_label(cwd, cfg),
        "installed_apps": apps.installed_aliases()[:MAX_APPS],
    }


def build_target_state(text: str, folder: str, candidates: list[Candidate]) -> dict[str, Any]:
    """State for target resolution: the request and the candidates by opaque id.

    Only labels go out (built per privacy.share_filenames / share_paths in candidates.py).
    """
    return {
        "request": text.strip(),
        "current_folder": folder,
        "candidates": {c.id: c.label for c in candidates},
    }


def build_generator_context(text: str, cwd: Path, cfg: AppConfig) -> GenContext:
    """Everything the command generator sees: the request (capped, redacted), OS, shell, folder."""
    return GenContext(
        request=redact_text(cap(text, cfg.generator.max_request_chars)),
        os=os_name(),
        shell=Path(cfg.terminal.shell).name or "bash",
        current_folder=folder_label(cwd, cfg),
    )
