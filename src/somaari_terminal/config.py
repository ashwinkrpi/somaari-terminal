"""Configuration: config/default.yaml overlaid with the user's config.yaml, validated by Pydantic.

get_config() is the only accessor the rest of the app uses; nothing else reads YAML.
"""

from __future__ import annotations

import functools
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from platformdirs import user_config_path, user_data_path
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from somaari_terminal.patterns import (
    DEFAULT_AI_READONLY,
    DEFAULT_AI_READONLY_DENY,
    DEFAULT_USER_CONFIRM,
    parse_pattern,
)

APP_NAME = "somaari-terminal"
# The app's name before 1.1.0; only migrate_legacy_dirs() uses it.
LEGACY_APP_NAME = "somaari-ai"

# Repo-relative: the app ships as an editable install from the repo (venv + install.sh).
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "default.yaml"


class ConfigError(Exception):
    """Config file missing required structure, unreadable, or failing validation."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RouterConfig(_Section):
    ai_routing: bool = True
    timeout_s: float = Field(default=8.0, gt=0)  # total Jev budget per request, retries included
    # Confidence gates. None = the defaults in ai/jev_questions.py (the only place numbers live).
    act_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    ask_threshold: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _ask_below_act(self) -> RouterConfig:
        if (
            self.act_threshold is not None
            and self.ask_threshold is not None
            and self.ask_threshold > self.act_threshold
        ):
            raise ValueError("router.ask_threshold must not exceed router.act_threshold")
        return self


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
    # sudo/doas/su run in the window (password typed there). True = open them in
    # handoff_terminal instead, as before 2026-10-04.
    privileged_in_handoff: bool = False
    scrollback_lines: int = Field(default=5000, ge=100)
    stop_grace_s: float = Field(default=2.0, gt=0)

    @field_validator("shell", "handoff_terminal")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be empty")
        return v.strip()


class BrowserConfig(_Section):
    # Preferred browser command; None = the system default via xdg-open.
    command: str | None = None
    # Tried in order only when xdg-open itself is missing.
    fallbacks: list[str] = Field(default_factory=lambda: ["brave-browser", "chromium"])


DEFAULT_SEARCH_ENGINES = {
    "duckduckgo": "https://duckduckgo.com/?q={query}",
    "google": "https://www.google.com/search?q={query}",
    "bing": "https://www.bing.com/search?q={query}",
    "brave": "https://search.brave.com/search?q={query}",
}


class SearchConfig(_Section):
    engine: str = "duckduckgo"
    engines: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_SEARCH_ENGINES))
    # Input starting with one of these is a web search; the rest is the query.
    prefixes: list[str] = Field(
        default_factory=lambda: ["?", "search for", "search", "google", "look up", "ddg"]
    )

    @field_validator("engines")
    @classmethod
    def _templates_valid(cls, v: dict[str, str]) -> dict[str, str]:
        for name, url in v.items():
            if "{query}" not in url:
                raise ValueError(f"engine {name!r} must contain {{query}}")
            if not url.startswith("https://"):
                raise ValueError(f"engine {name!r} must be an https URL")
        return v

    @field_validator("prefixes")
    @classmethod
    def _prefixes_non_empty(cls, v: list[str]) -> list[str]:
        cleaned = [p.strip() for p in v]
        if not all(cleaned):
            raise ValueError("search prefixes must not be empty")
        return cleaned

    @model_validator(mode="after")
    def _engine_known(self) -> SearchConfig:
        if self.engine not in self.engines:
            raise ValueError(f"search.engine {self.engine!r} is not in search.engines")
        return self


class ApplicationsConfig(_Section):
    # Spoken name (lowercase) -> command. Only used if the command is installed.
    aliases: dict[str, str] = Field(
        default_factory=lambda: {
            "files": "thunar",
            "file manager": "thunar",
            "browser": "brave-browser",
            "web browser": "brave-browser",
            "code": "code",
            "vs code": "code",
            "vscode": "code",
            "visual studio code": "code",
            "editor": "code",
            "text editor": "mousepad",
            "terminal": "xfce4-terminal",
        }
    )

    @field_validator("aliases")
    @classmethod
    def _lowercase_keys(cls, v: dict[str, str]) -> dict[str, str]:
        return {" ".join(k.lower().split()): cmd for k, cmd in v.items()}


class CandidatesConfig(_Section):
    """Where `open the README` / `open the PDF I downloaded yesterday` look (candidates.py)."""

    # Newest items here are offered for open_file/open_directory; the folders themselves too.
    recent_dirs: list[str] = Field(
        default_factory=lambda: ["~/Downloads", "~/Documents", "~/Desktop"]
    )
    recent_limit: int = Field(default=15, ge=1, le=50)  # newest entries per recent dir
    cwd_depth: int = Field(default=1, ge=1, le=2)  # 2 = also one level of subfolders
    max_candidates: int = Field(default=100, ge=5, le=120)  # Jev Choice allows up to 255
    scan_time_s: float = Field(default=0.3, gt=0, le=5)  # stop scanning and use what was found
    # Named folders, e.g. projects: ~/code. Missing ones are skipped.
    bookmarks: dict[str, str] = Field(default_factory=dict)

    @field_validator("recent_dirs")
    @classmethod
    def _dirs_absolute(cls, v: list[str]) -> list[str]:
        for path in v:
            if not (path.startswith("/") or path == "~" or path.startswith("~/")):
                raise ValueError(f"recent dir {path!r} must be absolute or start with ~/")
        return v

    @field_validator("bookmarks")
    @classmethod
    def _bookmarks_valid(cls, v: dict[str, str]) -> dict[str, str]:
        out = {}
        for name, path in v.items():
            if not name.strip():
                raise ValueError("bookmark names must not be empty")
            if not (path.startswith("/") or path == "~" or path.startswith("~/")):
                raise ValueError(f"bookmark {name!r} must be absolute or start with ~/")
            out[" ".join(name.lower().split())] = path
        return out


class SecurityConfig(_Section):
    # Hard blocks are built into security.py; these lists can only add to them, never remove.
    extra_blocked_patterns: list[str] = Field(default_factory=list)  # regexes on the raw text
    protected_paths: list[str] = Field(default_factory=list)  # absolute or ~/…
    block_device_patterns: list[str] = Field(default_factory=list)  # regexes on /dev paths
    confirm_user_sudo: bool = True
    # Command patterns (syntax in patterns.py). Typed commands matching user_confirm need
    # confirmation; AI commands run directly only if every part matches ai_readonly and
    # none matches ai_readonly_deny.
    user_confirm: list[str] = Field(default_factory=lambda: list(DEFAULT_USER_CONFIRM))
    ai_readonly: list[str] = Field(default_factory=lambda: list(DEFAULT_AI_READONLY))
    ai_readonly_deny: list[str] = Field(default_factory=lambda: list(DEFAULT_AI_READONLY_DENY))

    @field_validator("extra_blocked_patterns", "block_device_patterns")
    @classmethod
    def _regexes_compile(cls, v: list[str]) -> list[str]:
        for pattern in v:
            if not pattern.strip():
                raise ValueError("patterns must not be empty")
            try:
                re.compile(pattern)
            except re.error as e:
                raise ValueError(f"invalid regex {pattern!r}: {e}") from e
        return v

    @field_validator("protected_paths")
    @classmethod
    def _paths_absolute(cls, v: list[str]) -> list[str]:
        for path in v:
            if not (path.startswith("/") or path == "~" or path.startswith("~/")):
                raise ValueError(f"protected path {path!r} must be absolute or start with ~/")
        return v

    @field_validator("user_confirm", "ai_readonly", "ai_readonly_deny")
    @classmethod
    def _patterns_parse(cls, v: list[str]) -> list[str]:
        for pattern in v:
            parse_pattern(pattern)  # ValueError names the bad entry
        return v


class JevConfig(_Section):
    enabled: bool = True
    model: str = "jev-latest"
    timeout_s: float = Field(default=5.0, gt=0)  # per HTTP attempt
    max_retries: int = Field(default=1, ge=0, le=3)
    log_decisions: bool = True  # data/logs/jev-decisions.jsonl, for threshold calibration

    @field_validator("model")
    @classmethod
    def _model_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("jev.model must not be empty")
        return v.strip()


ProviderName = Literal["anthropic", "openrouter", "ollama"]
CloudProviderName = Literal["anthropic", "openrouter"]


class GeneratorConfig(_Section):
    # Free tier first (OpenRouter's Free Models Router), Claude API as the fallback.
    providers: list[ProviderName] = Field(default_factory=lambda: ["openrouter", "anthropic"])
    # Model per cloud provider (ids checked against the provider docs; Ollama: ollama.model).
    models: dict[CloudProviderName, str] = Field(
        default_factory=lambda: {"openrouter": "openrouter/free", "anthropic": "claude-haiku-4-5"}
    )
    # Seconds per request. Generous for OpenRouter: some free models are reasoning models.
    timeouts: dict[CloudProviderName, float] = Field(
        default_factory=lambda: {"openrouter": 45.0, "anthropic": 20.0}
    )
    max_tokens: int = Field(default=512, ge=16, le=4096)  # visible output of a command proposal
    answer_max_tokens: int = Field(default=1024, ge=16, le=8192)  # ask_ai answers
    # Added to OpenRouter's max_tokens: free reasoning models count their thinking against it.
    openrouter_reasoning_tokens: int = Field(default=1024, ge=0, le=8192)
    max_request_chars: int = Field(default=4000, ge=100, le=20000)  # longer requests are cut

    @field_validator("providers")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("providers must not repeat")
        return v

    @field_validator("models")
    @classmethod
    def _models_non_empty(cls, v: dict[str, str]) -> dict[str, str]:
        for name, model in v.items():
            if not model.strip():
                raise ValueError(f"generator.models.{name} must not be empty")
        return {k: m.strip() for k, m in v.items()}

    @field_validator("timeouts")
    @classmethod
    def _timeouts_positive(cls, v: dict[str, float]) -> dict[str, float]:
        for name, seconds in v.items():
            if seconds <= 0:
                raise ValueError(f"generator.timeouts.{name} must be > 0")
        return v


class OllamaConfig(_Section):
    enabled: bool = False
    host: str = "http://localhost:11434"
    model: str = "qwen2.5-coder:3b"
    timeout_s: float = Field(default=60.0, gt=0)

    @field_validator("host")
    @classmethod
    def _host_http(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("http://", "https://")):
            raise ValueError("ollama.host must be an http(s) URL, e.g. http://localhost:11434")
        return v

    @field_validator("model")
    @classmethod
    def _model_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("ollama.model must not be empty")
        return v.strip()


class PrivacyConfig(_Section):
    allow_cloud: bool = True
    share_paths: bool = False  # send full paths to AI services (default: folder names only)
    share_filenames: bool = True  # send file/folder names of open-candidates to Jev
    # "summarise that": at most this many characters of the last command's output (its tail,
    # redacted) go to the generator. 0 = never send command output.
    output_chars: int = Field(default=2000, ge=0, le=20000)


class HistoryConfig(_Section):
    persist: bool = True  # append finished turns (redacted) to history/turns.jsonl
    # Recall and the History panel come from the login shell's own history file
    # (shell_history.py); save_commands appends the commands run here to it (redacted).
    save_commands: bool = True
    shell_history_file: str = ""  # "" = the login shell's file ($HISTFILE, rc files, default)
    max_commands: int = Field(default=1000, ge=0, le=100_000)  # newest entries loaded
    max_turns: int = Field(default=50, ge=1, le=1000)  # kept in memory this session
    context_turns: int = Field(default=5, ge=0, le=20)  # recent turns AI requests may see
    context_chars: int = Field(default=1500, ge=0, le=10_000)  # their JSON size budget
    panel_commands: int = Field(default=50, ge=1, le=1000)  # recent commands in the side panel

    @field_validator("shell_history_file")
    @classmethod
    def _history_file_absolute(cls, v: str) -> str:
        v = v.strip()
        if v and not (v.startswith(("/", "~/", "$"))):
            raise ValueError("history.shell_history_file must be absolute or start with ~/")
        return v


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
    show_decisions: bool = True  # full [AI] block (intent, %, query/target); false = one line
    timestamps: bool = False  # [HH:MM:SS] before each echoed command line
    side_panel: bool = True  # History/Favourites panel shown (Ctrl+B / Panel button toggle)


class AppConfig(_Section):
    router: RouterConfig = Field(default_factory=RouterConfig)
    terminal: TerminalConfig = Field(default_factory=TerminalConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    applications: ApplicationsConfig = Field(default_factory=ApplicationsConfig)
    candidates: CandidatesConfig = Field(default_factory=CandidatesConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    jev: JevConfig = Field(default_factory=JevConfig)
    generator: GeneratorConfig = Field(default_factory=GeneratorConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    history: HistoryConfig = Field(default_factory=HistoryConfig)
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


def migrate_legacy_dirs() -> list[str]:
    """Move the pre-rename config and data folders to their new paths; returns one note per action.

    Each folder is handled on its own. If both the old and new folder exist, the new one wins and
    nothing is merged. A failed move is reported and the app carries on with a fresh folder.
    """
    notes: list[str] = []
    for label, finder in (("config", user_config_path), ("data", user_data_path)):
        old = finder(LEGACY_APP_NAME, appauthor=False)
        new = finder(APP_NAME, appauthor=False)
        if not old.is_dir():
            continue
        if new.exists():
            notes.append(f"both {label} folders exist: using {new}, ignoring {old}")
            continue
        try:
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
        except OSError as e:
            notes.append(f"could not move {label} folder {old} to {new}: {e}")
        else:
            notes.append(f"moved {label} folder {old} to {new}")
    return notes


@functools.cache
def get_config() -> AppConfig:
    """The app-wide config, loaded once. Call get_config.cache_clear() to reload."""
    return load_config()


# The settings the GUI's Settings dialog edits, as dotted keys; `config` in the CLI lists the
# same ones (tests keep the two in step). Any other key can still be set by hand in the file.
SETTINGS_KEYS = (
    "ui.show_decisions",
    "ui.timestamps",
    "history.panel_commands",
    "jev.enabled",
    "router.act_threshold",
    "router.ask_threshold",
    "generator.providers",
    "generator.models",
    "ollama.enabled",
    "ollama.model",
    "ollama.host",
    "privacy.allow_cloud",
    "privacy.share_paths",
    "privacy.share_filenames",
    "privacy.output_chars",
    "search.engine",
    "browser.command",
    "terminal.handoff_terminal",
)


def format_value(value: Any) -> str:
    """A config value as it would be typed after `config set KEY` (CLI)."""
    if isinstance(value, str):
        return value if value else '""'
    text = yaml.safe_dump(value, default_flow_style=True, width=1000).strip()
    return text.removesuffix("...").strip()


def parse_value(text: str) -> Any:
    """YAML scalars and flow lists: true, 0.8, null, [openrouter, anthropic]; else the text."""
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        return text


USER_FILE_HEADER = (
    "# somaari-terminal user settings: overrides config/default.yaml (nested sections merge).\n"
    "# The settings dialog rewrites this file; comments here are not kept.\n"
)


def _get_path(data: Mapping[str, Any], parts: list[str]) -> Any:
    for part in parts:
        if not isinstance(data, Mapping) or part not in data:
            return None
        data = data[part]
    return data


def _set_path(data: dict[str, Any], parts: list[str], value: Any) -> None:
    for part in parts[:-1]:
        child = data.get(part)
        if not isinstance(child, dict):
            child = data[part] = {}
        data = child
    data[parts[-1]] = value


def _drop_path(data: dict[str, Any], parts: list[str]) -> None:
    """Remove a dotted key and any mapping it leaves empty."""
    if len(parts) == 1:
        data.pop(parts[0], None)
        return
    child = data.get(parts[0])
    if isinstance(child, dict):
        _drop_path(child, parts[1:])
        if not child:
            data.pop(parts[0])


def save_user_settings(
    changes: Mapping[str, Any], default_path: Path | None = None, user_path: Path | None = None
) -> AppConfig:
    """Apply dotted-key settings (`ui.timestamps`: True) to the user's config.yaml.

    A value equal to the default is removed from the user file rather than written, so the file
    only holds real overrides. The merged result is validated first: on ConfigError nothing is
    written. Other keys in the user file are kept. Returns the new config and clears
    get_config()'s cache.
    """
    paths = app_paths()
    default_path = default_path or paths.default_config
    user_path = user_path or paths.config_file
    base = _read_yaml(default_path) if default_path.is_file() else {}
    overlay = _read_yaml(user_path) if user_path.is_file() else {}
    try:
        defaults = AppConfig.model_validate(base).model_dump()
    except ValidationError as e:
        raise ConfigError(f"invalid config ({default_path}):\n{_format_errors(e)}") from e
    for key, value in changes.items():
        parts = key.split(".")
        if value == _get_path(defaults, parts):
            _drop_path(overlay, parts)
        else:
            _set_path(overlay, parts, value)
    try:
        cfg = AppConfig.model_validate(_deep_merge(base, overlay))
    except ValidationError as e:
        raise ConfigError(f"invalid settings:\n{_format_errors(e)}") from e

    text = USER_FILE_HEADER + (yaml.safe_dump(overlay, sort_keys=False) if overlay else "")
    user_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=user_path.parent, prefix=".config-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, user_path)
    except OSError as e:
        Path(tmp).unlink(missing_ok=True)
        raise ConfigError(f"cannot write {user_path}: {e.strerror}") from e
    get_config.cache_clear()
    return cfg
