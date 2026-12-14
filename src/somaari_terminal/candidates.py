"""Real things `open …` can mean: files, folders and apps gathered cheaply, with capped effort.

Jev picks among these by opaque id (c01, c02, …) and code opens the path it holds for that id,
so an AI answer can never name a path of its own. Scanning is bounded: depth 1–2, per-source
and total caps, a time budget, no following symlinks out of home, hidden entries only on request.
Labels are computed here (relative times, sizes, locations): dates and numbers belong in code.
"""

from __future__ import annotations

import os
import re
import stat
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from somaari_terminal.config import AppConfig
from somaari_terminal.openers import AppRegistry

CandidateKind = Literal["file", "directory", "application"]
CandidateSource = Literal["history", "cwd", "recent", "known_dir", "bookmark", "app"]
OPEN_INTENTS = ("open_file", "open_directory", "open_application")


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str  # opaque option id sent to Jev
    kind: CandidateKind
    label: str  # what Jev sees (respects privacy.share_filenames / share_paths)
    display: str  # what the user sees in the chooser (local only)
    path: str | None = None  # absolute; files and folders
    app_name: str | None = None  # AppRegistry.find() name; applications
    source: CandidateSource
    mtime: float | None = None


@dataclass(frozen=True)
class RecentPath:
    """A path an earlier turn listed or opened (context.recent_paths): offered first."""

    path: str  # absolute
    how: Literal["listed", "opened"]
    turns_ago: int = 1


# --- request hints -----------------------------------------------------------------------------

_IMAGE = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".heic", ".tif", ".tiff"}
_VIDEO = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v"}
_AUDIO = {".mp3", ".flac", ".ogg", ".wav", ".m4a", ".opus", ".aac"}
_DOCUMENT = {".pdf", ".doc", ".docx", ".odt", ".rtf", ".md", ".txt"}
_SHEET = {".xls", ".xlsx", ".ods", ".csv"}
_TEXT = {".txt", ".md", ".rst", ".log"}

# Words in the request → extensions to keep (open_file only). No match → no filter.
TYPE_WORDS: dict[str, set[str]] = {
    **dict.fromkeys(("pdf", "pdfs"), {".pdf"}),
    **dict.fromkeys(
        (
            "image",
            "images",
            "photo",
            "photos",
            "picture",
            "pictures",
            "screenshot",
            "screenshots",
            "png",
            "jpg",
            "jpeg",
        ),
        _IMAGE,
    ),  # fmt: skip
    **dict.fromkeys(("video", "videos", "movie", "movies", "mp4", "clip"), _VIDEO),
    **dict.fromkeys(("music", "song", "songs", "audio", "mp3", "track"), _AUDIO),
    **dict.fromkeys(("document", "documents", "doc", "docx", "odt"), _DOCUMENT),
    **dict.fromkeys(("spreadsheet", "spreadsheets", "xlsx", "csv", "sheet"), _SHEET),
    **dict.fromkeys(("markdown", "md", "txt", "text", "notes", "log"), _TEXT),
    **dict.fromkeys(("python", "script", "py"), {".py", ".sh"}),
}

_TYPE_NAMES = {
    ".pdf": "PDF",
    ".md": "Markdown file",
    ".txt": "text file",
    ".py": "Python script",
    ".sh": "shell script",
    ".csv": "CSV spreadsheet",
    ".doc": "Word document",
    ".docx": "Word document",
    ".odt": "document",
    **dict.fromkeys(_IMAGE, "image"),
    **dict.fromkeys(_VIDEO, "video"),
    **dict.fromkeys(_AUDIO, "audio file"),
    **dict.fromkeys((".xls", ".xlsx", ".ods"), "spreadsheet"),
}

_WORD_RE = re.compile(r"[a-z0-9]+")


def requested_extensions(text: str) -> set[str]:
    exts: set[str] = set()
    for word in _WORD_RE.findall(text.lower()):
        if match := TYPE_WORDS.get(word):
            exts.update(match)
    return exts


def wants_hidden(text: str) -> bool:
    """`open the hidden config`, `open .bashrc`: include dot-entries."""
    return "hidden" in _WORD_RE.findall(text.lower()) or bool(re.search(r"(?:^|\s)\.\w", text))


# --- labels ------------------------------------------------------------------------------------


def relative_time(mtime: float, now: float, today: date | None = None) -> str:
    delta = now - mtime
    if delta < 60:
        return "just now"
    if delta < 3600:
        minutes = int(delta // 60)
        return f"{minutes} minute{'s' * (minutes != 1)} ago"
    if delta < 6 * 3600:
        hours = int(delta // 3600)
        return f"{hours} hour{'s' * (hours != 1)} ago"
    then = datetime.fromtimestamp(mtime).date()
    if today is None:
        today = datetime.fromtimestamp(now).date()
    days = (today - then).days
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    if days < 14:
        return "last week"
    if then.year == today.year:
        return f"in {then.strftime('%B')}"
    return f"in {then.year}"


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} bytes"  # unreachable


def type_name(path: Path) -> str:
    return _TYPE_NAMES.get(path.suffix.lower()) or (
        f"{path.suffix[1:].upper()} file" if path.suffix else "file"
    )


def tilde(path: Path, home: Path) -> str:
    try:
        rel = path.relative_to(home)
    except ValueError:
        return str(path)
    return "~" if rel == Path(".") else f"~/{rel}"


# --- scanning ----------------------------------------------------------------------------------


@dataclass
class _Item:
    kind: CandidateKind
    path: Path
    source: CandidateSource
    where: str  # "current folder", "Downloads", …, as shown to Jev (no full path by default)
    mtime: float | None = None
    size: int | None = None
    bookmark: str | None = None
    recent: str | None = None  # "listed by the previous request", …


class _Budget:
    def __init__(self, seconds: float, clock: Callable[[], float]):
        self._clock = clock
        self._deadline = clock() + seconds

    @property
    def expired(self) -> bool:
        return self._clock() >= self._deadline


class _Scanner:
    def __init__(self, roots: list[Path], hidden: bool, budget: _Budget):
        self.roots = roots  # symlinks may only point inside these
        self.hidden = hidden
        self.budget = budget

    def _inside_roots(self, path: Path) -> bool:
        try:
            target = Path(os.path.realpath(path))
        except OSError:
            return False
        return any(target == r or target.is_relative_to(r) for r in self.roots)

    def entries(self, directory: Path, depth: int) -> list[tuple[Path, bool, os.stat_result]]:
        """(path, is_dir, stat) under directory; symlinked dirs are listed, never entered."""
        found: list[tuple[Path, bool, os.stat_result]] = []
        pending = deque([(directory, 1)])
        while pending and not self.budget.expired:
            current, level = pending.popleft()
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        if self.budget.expired:
                            break
                        if entry.name.startswith(".") and not self.hidden:
                            continue
                        try:
                            link = entry.is_symlink()
                            if link and not self._inside_roots(Path(entry.path)):
                                continue  # never follow a link out of home
                            is_dir = entry.is_dir(follow_symlinks=link)
                            stat = entry.stat(follow_symlinks=link)
                        except OSError:
                            continue
                        path = Path(entry.path)
                        found.append((path, is_dir, stat))
                        if is_dir and not link and level < depth:
                            pending.append((path, level + 1))
            except OSError:
                continue
        return found


def _where(directory: Path, base_label: str, base: Path, share_paths: bool) -> str:
    if share_paths:
        return str(directory)
    rel = directory.relative_to(base) if directory.is_relative_to(base) else None
    return base_label if rel in (None, Path(".")) else f"{base_label}/{rel}"


def _expand(path: str, home: Path) -> Path:
    return home / path[2:] if path.startswith("~/") else (home if path == "~" else Path(path))


def gather(
    intent: str,
    text: str,
    cwd: Path,
    env: Mapping[str, str],
    cfg: AppConfig,
    apps: AppRegistry,
    now: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    recent: Sequence[RecentPath] = (),
) -> list[Candidate]:
    """Candidates for an open_* intent, capped at candidates.max_candidates. Blocking I/O.

    `recent` (files/folders earlier turns listed or opened) come first, labelled as such, so
    "open the main one" after "show the python files" can pick from what was just shown.
    """
    c, privacy = cfg.candidates, cfg.privacy
    now = time.time() if now is None else now
    if intent == "open_application":
        entries = apps.list_apps()[: c.max_candidates]
        return [
            Candidate(
                id=_id(i),
                kind="application",
                label=f"{app.name} — application" + (f" ({app.command[0]})" if app.command else ""),
                display=app.name,
                app_name=app.name,
                source="app",
            )
            for i, app in enumerate(entries, 1)
        ]
    if intent not in ("open_file", "open_directory"):
        return []

    home = Path(env.get("HOME") or Path.home())
    roots = [home] if cwd.is_relative_to(home) else [home, cwd]
    scanner = _Scanner(roots, wants_hidden(text), _Budget(c.scan_time_s, clock))
    want_dirs = intent == "open_directory"
    cwd_cap = max(c.max_candidates * 2 // 3, 1)
    recent_cap = max(c.max_candidates // 3, 1)
    items: list[_Item] = []

    def add(path: Path, is_dir: bool, st: os.stat_result, source, where, bookmark=None):
        items.append(
            _Item(
                kind="directory" if is_dir else "file",
                path=path,
                source=source,
                where=where,
                mtime=st.st_mtime,
                size=None if is_dir else st.st_size,
                bookmark=bookmark,
            )
        )

    # 0. What recent turns listed or opened (still existing, of the wanted kind), newest first.
    for r in recent[:recent_cap]:
        path = Path(r.path)
        try:
            st = path.stat()
        except OSError:
            continue
        is_dir = stat.S_ISDIR(st.st_mode)
        if is_dir != want_dirs or (path.name.startswith(".") and not scanner.hidden):
            continue
        items.append(
            _Item(
                kind="directory" if is_dir else "file",
                path=path,
                source="history",
                where=_recent_where(path.parent, cwd, privacy.share_paths),
                mtime=st.st_mtime,
                size=None if is_dir else st.st_size,
                recent=recent_note(r),
            )
        )
    if items:
        items = _filter_types_items(items, text, want_dirs)

    # 1. The current folder (depth 1–2), by name.
    cwd_entries = [e for e in scanner.entries(cwd, c.cwd_depth) if e[1] == want_dirs]
    cwd_entries = _filter_types(cwd_entries, text, want_dirs)
    for path, is_dir, st in sorted(cwd_entries, key=lambda e: str(e[0]).lower())[:cwd_cap]:
        add(
            path, is_dir, st, "cwd", _where(path.parent, "current folder", cwd, privacy.share_paths)
        )

    # 2. Recent dirs: the newest files in each (open_file), or the folders themselves.
    for raw in c.recent_dirs:
        directory = _expand(raw, home)
        if not directory.is_dir():
            continue
        label = directory.name or str(directory)
        if want_dirs:
            _add_dir(add, directory, "known_dir", "home folder", home, privacy.share_paths)
            continue
        recent = [e for e in scanner.entries(directory, 1) if not e[1]]
        recent = _filter_types(recent, text, want_dirs)
        recent.sort(key=lambda e: e[2].st_mtime, reverse=True)
        for path, is_dir, st in recent[: c.recent_limit]:
            add(
                path,
                is_dir,
                st,
                "recent",
                _where(path.parent, label, directory, privacy.share_paths),
            )

    if want_dirs:
        # 3. Bookmarks (before home folders, so a bookmarked folder keeps its bookmark label),
        # then 4. top-level folders of home (Music, Pictures, projects…).
        for name, raw in c.bookmarks.items():
            path = _expand(raw, home)
            if path.is_dir():
                _add_dir(add, path, "bookmark", "bookmark", home, privacy.share_paths, name)
        if cwd != home:
            home_dirs = sorted(scanner.entries(home, 1), key=lambda e: e[0].name.lower())
            for path, is_dir, st in home_dirs:
                if is_dir:
                    where = _where(home, "home folder", home, privacy.share_paths)
                    add(path, True, st, "known_dir", where)

    return _to_candidates(_dedupe(items), c.max_candidates, now, home, privacy)


def _recent_where(directory: Path, cwd: Path, share_paths: bool) -> str:
    if share_paths or directory.is_relative_to(cwd):
        return _where(directory, "current folder", cwd, share_paths)
    return directory.name or "/"  # a folder name only, like the current folder label


def recent_note(r: RecentPath) -> str:
    when = "the previous request" if r.turns_ago <= 1 else f"a request {r.turns_ago} turns ago"
    return f"{r.how} by {when}"


def _filter_types_items(items: list[_Item], text: str, want_dirs: bool) -> list[_Item]:
    exts = requested_extensions(text) if not want_dirs else set()
    if not exts:
        return items
    return [i for i in items if i.path.suffix.lower() in exts]


def _add_dir(add, path: Path, source, where: str, home: Path, share_paths: bool, bookmark=None):
    try:
        st = path.stat()
    except OSError:
        return
    add(path, True, st, source, str(path.parent) if share_paths else where, bookmark)


def _filter_types(entries: list, text: str, want_dirs: bool) -> list:
    exts = requested_extensions(text) if not want_dirs else set()
    if not exts:
        return entries
    kept = [e for e in entries if e[0].suffix.lower() in exts]
    return kept or entries  # nothing of that type: don't hide everything


def _dedupe(items: list[_Item]) -> list[_Item]:
    """The same path from two sources (Downloads in cwd and as a recent dir): first wins.

    By path, not realpath: a symlink and its target are both real, separate entries.
    """
    seen: set[str] = set()
    out = []
    for item in items:
        key = os.path.normpath(item.path)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _id(i: int) -> str:
    return f"c{i:02d}"


def _to_candidates(
    items: list[_Item], cap: int, now: float, home: Path, privacy
) -> list[Candidate]:
    out = []
    today = datetime.fromtimestamp(now).date()
    for i, item in enumerate(items[:cap], 1):
        name = item.path.name or str(item.path)
        parts = ["folder" if item.kind == "directory" else type_name(item.path)]
        if item.size is not None:
            parts.append(human_size(item.size))
        rel_time = relative_time(item.mtime, now, today) if item.mtime is not None else None
        if rel_time is not None:
            parts.append(f"modified {rel_time}")
        parts.append(f'bookmark "{item.bookmark}"' if item.bookmark else f"in {item.where}")
        if item.recent:
            parts.append(item.recent)
        details = ", ".join(parts)
        label = f"{name} — {details}" if privacy.share_filenames else details
        age = f" · {rel_time}" if rel_time is not None else ""
        mark = f' (bookmark "{item.bookmark}")' if item.bookmark else ""
        display = f"{name}{mark} — {tilde(item.path.parent, home)}{age}"
        out.append(
            Candidate(
                id=_id(i),
                kind=item.kind,
                label=label,
                display=display,
                path=str(item.path),
                source=item.source,
                mtime=item.mtime,
            )
        )
    return out
