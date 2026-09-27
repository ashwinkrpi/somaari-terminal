"""Configuration: config/default.yaml overlaid with the user's config.yaml, validated by Pydantic.

get_config() is the only accessor the rest of the app uses; nothing else reads YAML.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from platformdirs import user_config_path, user_data_path
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

APP_NAME = "somaari-ai"

# Repo-relative: the app ships as an editable install from the repo (venv + install.sh).
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "default.yaml"


class ConfigError(Exception):
    """Config file missing required structure, unreadable, or failing validation."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RouterConfig(_Section):
    # Thresholds live in ai/jev_questions.py, never here.
    ai_routing: bool = True
    timeout_s: float = Field(default=8.0, gt=0)


class TerminalConfig(_Section):
    shell: str = "/bin/bash"
    handoff_terminal: str = "xfce4-terminal"
    # Full-screen/interactive programs opened in handoff_terminal instead of the PTY view.
    handoff_programs: list[str] = Field(
        default_factory=lambda: [
            "top",
            "htop",
            "btop",
            "vim",
            "vi",
            "nano",
            "less",
            "more",
            "man",
            "ssh",
            "mc",
            "watch",
        ]
    )
    # Handed off only when run with no arguments (a bare REPL or shell).
    handoff_programs_no_args: list[str] = Field(
        default_factory=lambda: ["python", "python3", "bash", "zsh"]
    )
    scrollback_lines: int = Field(default=5000, ge=100)
    stop_grace_s: float = Field(default=2.0, gt=0)


class BrowserConfig(_Section):
    opener: str = "xdg-open"
    fallbacks: list[str] = Field(default_factory=lambda: ["brave-browser", "chromium"])


class SearchConfig(_Section):
    engine_url: str = "https://duckduckgo.com/?q={query}"
    prefixes: list[str] = Field(default_factory=lambda: ["?", "search "])

    @field_validator("engine_url")
    @classmethod
    def _has_query_placeholder(cls, v: str) -> str:
        if "{query}" not in v:
            raise ValueError("engine_url must contain {query}")
        if not v.startswith(("https://", "http://")):
            raise ValueError("engine_url must be an http(s) URL")
        return v


class ApplicationsConfig(_Section):
    aliases: dict[str, str] = Field(
        default_factory=lambda: {
            "files": "thunar",
            "browser": "brave-browser",
            "code": "code",
            "terminal": "xfce4-terminal",
        }
    )


class SecurityConfig(_Section):
    # Extra hard-block patterns on top of the built-in list; config can only add, never remove.
    extra_blocked_patterns: list[str] = Field(default_factory=list)
    confirm_user_sudo: bool = True


class JevConfig(_Section):
    enabled: bool = True
    timeout_s: float = Field(default=5.0, gt=0)


ProviderName = Literal["anthropic", "openrouter", "ollama"]


class GeneratorConfig(_Section):
    # Free tier first (OpenRouter's Free Models Router), Claude API as the fallback.
    providers: list[ProviderName] = Field(default_factory=lambda: ["openrouter", "anthropic"])
    # None = not configured yet; the Anthropic id is confirmed against provider docs in Stage 8.
    models: dict[ProviderName, str | None] = Field(
        default_factory=lambda: {"anthropic": None, "openrouter": "openrouter/free"}
    )
    timeout_s: float = Field(default=20.0, gt=0)
    max_tokens: int = Field(default=512, ge=16)

    @field_validator("providers")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("providers must not repeat")
        return v


class OllamaConfig(_Section):
    enabled: bool = False
    host: str = "http://localhost:11434"
    model: str = "qwen2.5-coder:3b"
    timeout_s: float = Field(default=60.0, gt=0)


class PrivacyConfig(_Section):
    allow_cloud: bool = True


class LoggingConfig(_Section):
    enabled: bool = True
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    max_bytes: int = Field(default=1_000_000, ge=10_000)
    backup_count: int = Field(default=3, ge=0)

    @field_validator("level", mode="before")
    @classmethod
    def _upper(cls, v: Any) -> Any:
        return v.upper() if isinstance(v, str) else v


class UiConfig(_Section):
    font_family: str = "Monospace"
    font_size: int = Field(default=11, ge=6, le=48)
    theme: Literal["dark", "light"] = "dark"


class AppConfig(_Section):
    router: RouterConfig = Field(default_factory=RouterConfig)
    terminal: TerminalConfig = Field(default_factory=TerminalConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    applications: ApplicationsConfig = Field(default_factory=ApplicationsConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    jev: JevConfig = Field(default_factory=JevConfig)
    generator: GeneratorConfig = Field(default_factory=GeneratorConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    ui: UiConfig = Field(default_factory=UiConfig)


@dataclass(frozen=True)
class AppPaths:
    config_dir: Path
    config_file: Path
    data_dir: Path
    log_dir: Path
    history_dir: Path
    default_config: Path


def app_paths() -> AppPaths:
    """Resolve XDG paths (honours XDG_CONFIG_HOME / XDG_DATA_HOME). Creates nothing."""
    config_dir = user_config_path(APP_NAME, appauthor=False)
    data_dir = user_data_path(APP_NAME, appauthor=False)
    return AppPaths(
        config_dir=config_dir,
        config_file=config_dir / "config.yaml",
        data_dir=data_dir,
        log_dir=data_dir / "logs",
        history_dir=data_dir / "history",
        default_config=DEFAULT_CONFIG_PATH,
    )


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ConfigError(f"cannot read {path}: {e.strerror}") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"invalid YAML in {path}: {e}") from e
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Merge overlay into base; nested mappings merge, everything else (lists too) replaces."""
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _format_errors(err: ValidationError) -> str:
    lines = []
    for e in err.errors():
        loc = ".".join(str(p) for p in e["loc"]) or "<root>"
        lines.append(f"  {loc}: {e['msg']}")
    return "\n".join(lines)


def load_config(default_path: Path | None = None, user_path: Path | None = None) -> AppConfig:
    """Load default YAML, overlay the user's file if it exists, validate."""
    paths = app_paths()
    default_path = default_path or paths.default_config
    user_path = user_path or paths.config_file

    merged = _read_yaml(default_path) if default_path.is_file() else {}
    sources = [str(default_path)] if default_path.is_file() else []
    if user_path.is_file():
        merged = _deep_merge(merged, _read_yaml(user_path))
        sources.append(str(user_path))

    try:
        return AppConfig.model_validate(merged)
    except ValidationError as e:
        where = " + ".join(sources) or "built-in defaults"
        raise ConfigError(f"invalid config ({where}):\n{_format_errors(e)}") from e


@functools.cache
def get_config() -> AppConfig:
    """The app-wide config, loaded once. Call get_config.cache_clear() to reload."""
    return load_config()
