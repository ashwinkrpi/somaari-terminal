"""Load the app's API keys from .env files into os.environ (only those keys, never overriding).

Only the known key names are taken: anything else in a .env file stays out of the environment,
so it can't leak into child processes. session.py strips these keys from child envs as well.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from dotenv import dotenv_values

from somaari_terminal.config import DEFAULT_CONFIG_PATH, app_paths
from somaari_terminal.session import PRIVATE_ENV_KEYS

REPO_ENV_FILE = DEFAULT_CONFIG_PATH.parents[1] / ".env"


def default_env_files() -> list[Path]:
    """Repo-root .env first (editable install), then ~/.config/somaari-terminal/.env."""
    return [REPO_ENV_FILE, app_paths().config_dir / ".env"]


def missing_api_keys(files: Iterable[Path] | None = None) -> list[str]:
    """Names of the API keys that no file sets to a non-empty value. Never returns values."""
    present: set[str] = set()
    for path in default_env_files() if files is None else files:
        if not path.is_file():
            continue
        try:
            values = dotenv_values(path)
        except OSError:
            continue
        present.update(name for name in PRIVATE_ENV_KEYS if (values.get(name) or "").strip())
    return sorted(PRIVATE_ENV_KEYS - present)


def load_api_keys(files: Iterable[Path] | None = None) -> list[str]:
    """Set missing API keys from the first file that has them. Returns the key names set."""
    loaded: list[str] = []
    for path in default_env_files() if files is None else files:
        if not path.is_file():
            continue
        try:
            values = dotenv_values(path)
        except OSError:
            continue
        for name in sorted(PRIVATE_ENV_KEYS):
            value = (values.get(name) or "").strip()
            if value and not os.environ.get(name):
                os.environ[name] = value
                loaded.append(name)
    return loaded
