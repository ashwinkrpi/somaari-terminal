"""Favourite commands: a short ordered list the user keeps, saved to favourites.json.

A favourite is one command line plus an optional name. A command that redaction would change
(it looks like it holds a secret) is refused, not saved redacted: a redacted command no longer
works, and secrets are never persisted. The list is loaded once at startup; edits change the
in-memory list (GUI thread) and the whole file is rewritten from a snapshot on the worker pool
(0600, atomic rename). No GUI imports.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from somaari_terminal.history import MAX_INPUT_CHARS, private_dir
from somaari_terminal.redact import MASK, redact_text

log = logging.getLogger(__name__)

FAVOURITES_FILE = "favourites.json"
MAX_NAME_CHARS = 80
MAX_FAVOURITES = 500


class FavouriteError(ValueError):
    """A favourite that can't be kept; the message is safe to show (never echoes the command)."""


class Favourite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=MAX_NAME_CHARS)
    command: str = Field(min_length=1, max_length=MAX_INPUT_CHARS)

    @property
    def label(self) -> str:
        return self.name or self.command


_LIST = TypeAdapter(list[Favourite])


def make_favourite(command: str, name: str = "") -> Favourite:
    """A checked Favourite, or FavouriteError saying what is wrong."""
    command, name = command.strip(), " ".join(name.split())
    if not command:
        raise FavouriteError("the command is empty")
    if "\n" in command or "\r" in command:
        raise FavouriteError("the command must be one line")
    if len(command) > MAX_INPUT_CHARS:
        raise FavouriteError(f"the command is longer than {MAX_INPUT_CHARS} characters")
    if len(name) > MAX_NAME_CHARS:
        raise FavouriteError(f"the name is longer than {MAX_NAME_CHARS} characters")
    if redact_text(command) != command or redact_text(name) != name:
        raise FavouriteError("it looks like it contains a secret — not saved")
    if MASK in command:  # recalled from saved history, where the secret was already removed
        raise FavouriteError(f"it contains {MASK} — type the full command to keep it")
    return Favourite(name=name, command=command)


class Favourites:
    """The favourites list. Mutators run on the GUI thread; save() is safe on a worker."""

    def __init__(self, path: Path | None):
        self.path = path  # None = not saved (tests, or nowhere to write)
        self.items: list[Favourite] = []
        self._index: dict[str, int] = {}
        self._lock = threading.Lock()
        self._version = 0  # bumped by every change
        self._written = 0  # the newest version on disk (an older snapshot never overwrites it)

    def _rebuild_index(self) -> None:
        self._index = {fav.command: i for i, fav in enumerate(self.items)}

    # --- reading -------------------------------------------------------------------------

    def load(self) -> list[Favourite]:
        """Read the file once (small). Missing → empty; unreadable/corrupt → empty + warning."""
        self.items = []
        self._index = {}
        if self.path is None or not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            items = _LIST.validate_python(data)
        except (OSError, ValueError, ValidationError) as e:
            log.warning("could not read favourites: %s", type(e).__name__)
            return []
        for fav in items[:MAX_FAVOURITES]:
            try:
                fav = make_favourite(fav.command, fav.name)
            except FavouriteError:
                continue  # hand-edited into something we would not have saved
            if fav.command not in self._index:
                self._index[fav.command] = len(self.items)
                self.items.append(fav)
        return list(self.items)

    def index_of(self, command: str) -> int | None:
        return self._index.get(command.strip())

    def contains(self, command: str) -> bool:
        return command.strip() in self._index

    # --- changes (GUI thread) --------------------------------------------------------------

    def add(self, command: str, name: str = "") -> Favourite:
        fav = make_favourite(command, name)
        if fav.command in self._index:
            raise FavouriteError("that command is already a favourite")
        if len(self.items) >= MAX_FAVOURITES:
            raise FavouriteError(f"at most {MAX_FAVOURITES} favourites")
        self._index[fav.command] = len(self.items)
        self.items.append(fav)
        self._version += 1
        return fav

    def update(self, index: int, command: str, name: str = "") -> Favourite:
        fav = make_favourite(command, name)
        other = self._index.get(fav.command)
        if other is not None and other != index:
            raise FavouriteError("that command is already a favourite")
        old_cmd = self.items[index].command
        self.items[index] = fav
        if old_cmd != fav.command:
            del self._index[old_cmd]
            self._index[fav.command] = index
        self._version += 1
        return fav

    def remove(self, index: int) -> Favourite:
        fav = self.items.pop(index)
        self._rebuild_index()
        self._version += 1
        return fav

    def move(self, index: int, step: int) -> int:
        """Move one place up (-1) or down (+1); returns the new index (unchanged at the ends)."""
        target = index + step
        if not 0 <= index < len(self.items) or not 0 <= target < len(self.items):
            return index
        self.items.insert(target, self.items.pop(index))
        lo, hi = min(index, target), max(index, target)
        for i in range(lo, hi + 1):
            self._index[self.items[i].command] = i
        self._version += 1
        return target

    def snapshot(self) -> tuple[int, list[Favourite]]:
        """(version, copy) to hand to save() on a worker."""
        return self._version, [f.model_copy() for f in self.items]

    # --- writing (any thread) --------------------------------------------------------------

    def save(self, version: int, items: list[Favourite]) -> None:
        """Rewrite the file (blocking, small). Errors are logged, not raised."""
        if self.path is None:
            return
        text = json.dumps([f.model_dump() for f in items], ensure_ascii=False, indent=1) + "\n"
        with self._lock:
            if version < self._written:
                return
            tmp = self.path.with_name(self.path.name + ".tmp")
            try:
                private_dir(self.path.parent)
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                tmp.replace(self.path)
                self._written = version
            except OSError as e:
                log.warning("could not save favourites: %s", e.strerror or e)
