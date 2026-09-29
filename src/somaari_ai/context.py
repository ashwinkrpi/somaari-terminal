"""What AI services are told: small, named, relevant fields only.

Jev gets a state (docs.typesafe.ai/concepts/state); the command generator gets a GenContext.
Privacy: the working directory goes out as its folder name only, unless privacy.share_paths.
Never environment variables or raw command output. Recent turns (history.py) go out as
summaries only: the redacted request, how it was handled, exit code, a few redacted output
lines (none when privacy.output_chars is 0), and names of files listed or opened (names
relative to that turn's folder; none when privacy.share_filenames is false). They are trimmed,
oldest first, to history.context_chars.
"""

from __future__ import annotations

import functools
import json
import os
import platform
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from somaari_ai.ai.generator import GenContext, RecentTurn, cap
from somaari_ai.candidates import Candidate, RecentPath
from somaari_ai.config import AppConfig
from somaari_ai.history import Turn, clip
from somaari_ai.openers import AppRegistry
from somaari_ai.redact import redact_text
from somaari_ai.session import Session

MAX_APPS = 30
EXCERPT_LINE_CHARS = 120
MAX_TURN_FILES = 12  # listed/opened names per turn sent to AI
GAP = "…"  # between the first and last output lines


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


# --- recent turns ------------------------------------------------------------------------------


def _name(path: str, base: Path, cfg: AppConfig) -> str:
    """A listed/opened path as AI sees it: relative to the turn's folder, else its name."""
    if cfg.privacy.share_paths or "://" in path:
        return path
    p = Path(path)
    if p.is_relative_to(base):
        return str(p.relative_to(base)) or p.name
    return p.name or path


def _excerpt(turn: Turn) -> list[str]:
    r = turn.result
    lines = [clip(x, EXCERPT_LINE_CHARS) for x in r.head]
    if r.tail:
        if r.lines > len(r.head) + len(r.tail):
            lines.append(GAP)
        lines += [clip(x, EXCERPT_LINE_CHARS) for x in r.tail]
    return lines


def summarize_turn(turn: Turn, cfg: AppConfig) -> RecentTurn:
    """One history turn → what AI services may see (already-redacted fields, capped)."""
    r, base = turn.result, Path(turn.cwd)
    files = cfg.privacy.share_filenames
    return RecentTurn(
        request=clip(redact_text(turn.input), cfg.generator.max_request_chars),
        handled_as=turn.route or "unknown",
        folder=folder_label(base, cfg),
        command=redact_text(turn.command),
        exit_code=r.exit_code,
        output_lines=r.lines,
        output_excerpt=_excerpt(turn) if cfg.privacy.output_chars else [],
        listed_files=[_name(p, base, cfg) for p in r.listed[:MAX_TURN_FILES]] if files else [],
        opened=[_name(p, base, cfg) for p in r.opened[:MAX_TURN_FILES]] if files else [],
    )


def _size(turns: Sequence[RecentTurn]) -> int:
    return len(json.dumps([t.payload() for t in turns], ensure_ascii=False))


def _shrink(turn: RecentTurn) -> list[RecentTurn]:
    """Smaller versions of a turn, largest first: fewer files, no excerpt, bare request."""
    return [
        turn.model_copy(update={"listed_files": turn.listed_files[:4]}),
        turn.model_copy(update={"listed_files": turn.listed_files[:4], "output_excerpt": []}),
        RecentTurn(request=clip(turn.request, 200), handled_as=turn.handled_as, folder=turn.folder),
    ]


def recent_turns(turns: Sequence[Turn], cfg: AppConfig) -> list[RecentTurn]:
    """The last history.context_turns turns, oldest first, within history.context_chars.

    Newest turns are kept first; the oldest are dropped (or shrunk) to fit the budget.
    """
    h = cfg.history
    if not h.context_turns or not h.context_chars:
        return []
    kept: list[RecentTurn] = []
    for turn in reversed(list(turns)[-h.context_turns :]):
        summary = summarize_turn(turn, cfg)
        for option in (summary, *_shrink(summary)):
            if _size([option, *kept]) <= h.context_chars:
                kept.insert(0, option)
                break
        else:
            break  # not even the bare request fits: older turns won't either
    return kept


def recent_paths(turns: Sequence[Turn], limit: int = 30) -> list[RecentPath]:
    """Files/folders earlier turns listed or opened, newest turn first, for `open …` candidates.

    Absolute local paths (these never go to AI as such; candidates.py builds the labels).
    """
    out: list[RecentPath] = []
    seen: set[str] = set()
    for age, turn in enumerate(reversed(list(turns)), 1):
        for how, paths in (("opened", turn.result.opened), ("listed", turn.result.listed)):
            for path in paths:
                if path in seen or not os.path.isabs(path):
                    continue
                seen.add(path)
                out.append(RecentPath(path=path, how=how, turns_ago=age))
                if len(out) >= limit:
                    return out
    return out


# --- state / context ---------------------------------------------------------------------------


def build_jev_state(
    text: str,
    cwd: Path,
    env: Mapping[str, str],
    cfg: AppConfig,
    apps: AppRegistry,
    recent: Sequence[RecentTurn] = (),
) -> dict[str, Any]:
    """The routing request's state. Call off the GUI thread (checks installed apps)."""
    state: dict[str, Any] = {
        "request": text.strip(),
        "system": {"os": os_name(), "desktop": desktop_name(env)},
        "current_folder": folder_label(cwd, cfg),
        "installed_apps": apps.installed_aliases()[:MAX_APPS],
    }
    if recent:
        state["recent_turns"] = [t.payload() for t in recent]
    return state


def build_target_state(
    text: str, folder: str, candidates: list[Candidate], recent_requests: Sequence[str] = ()
) -> dict[str, Any]:
    """State for target resolution: the request and the candidates by opaque id.

    Only labels go out (built per privacy.share_filenames / share_paths in candidates.py).
    """
    state: dict[str, Any] = {
        "request": text.strip(),
        "current_folder": folder,
        "candidates": {c.id: c.label for c in candidates},
    }
    if recent_requests:
        state["recent_requests"] = list(recent_requests)
    return state


def build_generator_context(
    text: str, cwd: Path, cfg: AppConfig, recent: Sequence[RecentTurn] = ()
) -> GenContext:
    """Everything the command generator sees: the request (capped, redacted), OS, shell, folder,
    and recent-turn summaries."""
    return GenContext(
        request=redact_text(cap(text, cfg.generator.max_request_chars)),
        os=os_name(),
        shell=Path(cfg.terminal.shell).name or "bash",
        current_folder=folder_label(cwd, cfg),
        recent_turns=list(recent),
    )


def build_context(
    text: str,
    session: Session,
    turns: Sequence[Turn],
    cfg: AppConfig,
    for_: Literal["jev", "generator"],
    apps: AppRegistry | None = None,
) -> dict[str, Any] | GenContext:
    """Jev state or generator context for `text`, with the recent turns (current one excluded).

    "jev" needs `apps` and checks installed apps: call it off the GUI thread.
    """
    recent = recent_turns(turns, cfg)
    if for_ == "jev":
        if apps is None:
            raise ValueError("the Jev state needs the app registry")
        return build_jev_state(text, session.cwd, session.env, cfg, apps, recent)
    return build_generator_context(text, session.cwd, cfg, recent)
