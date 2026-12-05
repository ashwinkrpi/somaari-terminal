"""About block and debug info, as specified by somaari-site/common/docs/ABOUT_SPEC.md.

Developer info, the debug field list, the collector and redaction come from somaari-common
(somaari_about, installed from somaari-site/common/python); this module adds the app's version,
build stamp, paths and the configured AI provider/model names (never keys or URLs). No network,
never raises, no GUI imports.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from somaari_about import as_text, collect, load_debug_fields, load_developer, redact

from somaari_terminal import __version__
from somaari_terminal.config import APP_NAME, AppConfig, ConfigError, app_paths, get_config

# Reported as key_dependencies (distribution names).
KEY_PACKAGES = ("PySide6-Essentials", "pydantic", "typesafe-sdk", "httpx2", "tree-sitter")
# Written by scripts/stamp_build.py (run by install.sh); git-ignored.
BUILD_INFO = Path(__file__).with_name("_build_info.json")
WIDTH = 80

_PROVIDER_LABELS = {"openrouter": "OpenRouter", "anthropic": "Anthropic", "ollama": "Ollama"}
_DEVELOPER_LABELS = {
    "name": "Name",
    "brand": "Brand",
    "website": "Website",
    "github": "GitHub",
    "email": "Email",
    "license_note": "License",
    "bug_report": "Bug reports",
}


class BuildStamp(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    commit: str = Field(pattern=r"^[0-9a-f]{4,12}$")
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


def build_info(path: Path | None = None) -> tuple[str | None, str | None]:
    """(commit, date) stamped at install; (None, None) from a plain checkout or a stale stamp.

    A stamp for another version is stale (the checkout was pulled without re-running
    install.sh), so it is ignored rather than reporting the wrong commit.
    """
    try:
        text = (path or BUILD_INFO).read_text(encoding="utf-8")
        stamp = BuildStamp.model_validate(json.loads(text))
    except (OSError, ValueError, ValidationError):
        return None, None
    if stamp.version != __version__:
        return None, None
    return stamp.commit, stamp.date


def ai_names(cfg: AppConfig) -> tuple[str | None, str | None]:
    """Configured AI provider and model names, in the order they are tried; never keys or URLs."""
    used = [p for p in cfg.generator.providers if p != "ollama" or cfg.ollama.enabled]
    providers, models = [], []
    for i, name in enumerate(used):
        providers.append(f"{_PROVIDER_LABELS[name]} ({'primary' if i == 0 else 'fallback'})")
        model = cfg.ollama.model if name == "ollama" else cfg.generator.models.get(name)
        models.append(model or "unknown")
    if cfg.router.ai_routing and cfg.jev.enabled:
        providers.append("TypeSafe Jev (routing)")
        models.append(cfg.jev.model)
    if not providers:
        return None, None
    provider = ", ".join(providers)
    if not cfg.privacy.allow_cloud:
        provider += "; cloud off"
    return provider, ", ".join(models)


def debug_info(cfg: AppConfig | None = None) -> dict:
    """The debug fields (keys exactly as somaari-common's debug-fields.json), redacted."""
    try:
        cfg = cfg or get_config()
        provider, model = ai_names(cfg)
    except (ConfigError, ValueError, OSError):  # an invalid config must not break About
        provider, model = "unknown", "unknown"
    try:
        paths = app_paths()
        dirs = {
            "data_dir": paths.data_dir,
            "config_dir": paths.config_dir,
            "log_dir": paths.log_dir,
        }
    except Exception:
        dirs = {}
    commit, date = build_info()
    return collect(
        APP_NAME,
        __version__,
        build_commit=commit,
        build_date=date,
        packages=KEY_PACKAGES,
        ai_provider=provider,
        ai_model=model,
        **dirs,
    )


def _developer() -> dict:
    try:
        return load_developer()
    except Exception:
        return {}


def debug_text(cfg: AppConfig | None = None) -> str:
    """The exact "Copy debug info" block from ABOUT_SPEC.md (one line per field)."""
    return as_text(debug_info(cfg), _developer())


def _fmt(value: object) -> str:
    if isinstance(value, list | tuple):
        return ", ".join(map(str, value)) or "none"
    return str(value) if value not in (None, "") else "unknown"


def _rows(pairs: list[tuple[str, str]], indent: int = 2) -> list[str]:
    """`Label: value` rows, values aligned and wrapped to WIDTH columns."""
    width = max(len(label) for label, _ in pairs) + 2
    pad = " " * (indent + width)
    lines = []
    for label, value in pairs:
        lines.extend(
            textwrap.wrap(
                value,
                width=WIDTH,
                initial_indent=" " * indent + f"{label}:".ljust(width),
                subsequent_indent=pad,
                break_on_hyphens=False,
            )
            or [" " * indent + f"{label}:"]
        )
    return lines


def about_lines(cfg: AppConfig | None = None) -> list[str]:
    """The About block for `--about` and the `about` command; every line fits WIDTH columns."""
    info = debug_info(cfg)
    try:
        labels = {f["key"]: f["label"] for f in load_debug_fields()}
    except Exception:
        labels = {}
    developer = redact(_developer())
    lines = [
        f"{APP_NAME} {info.get('app_version', __version__)}",
        f"Build: {info.get('build_commit', 'dev')} ({info.get('build_date', 'unknown')})",
        "",
        "Developer",
        *_rows(
            [
                (_DEVELOPER_LABELS.get(k, k.replace("_", " ").capitalize()), _fmt(v))
                for k, v in developer.items()
            ]
            or [("Developer", "unknown")]
        ),
        "",
        "Debug info",
        *_rows([(labels.get(k, k), _fmt(v)) for k, v in info.items()]),
        "",
        "Copy debug info: `about copy` in the app, or `somaari-terminal --about --copy`.",
    ]
    return lines
