"""Terminal-looking widgets: the read-only output area and the single-line command input."""

from __future__ import annotations

import getpass
import socket
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QKeyEvent,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QWidget


class OutputKind(StrEnum):
    STDOUT = "stdout"
    STDERR = "stderr"
    SYSTEM = "system"
    AI = "ai"
    PROMPT = "prompt"


THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "background": "#1e1e1e",
        "input_background": "#252526",
        "border": "#3c3c3c",
        "foreground": "#d4d4d4",
        OutputKind.STDOUT: "#d4d4d4",
        OutputKind.STDERR: "#f14c4c",
        OutputKind.SYSTEM: "#808890",
        OutputKind.AI: "#c586c0",
        OutputKind.PROMPT: "#4ec9b0",
    },
    "light": {
        "background": "#fbfbfb",
        "input_background": "#ffffff",
        "border": "#c8c8c8",
        "foreground": "#1e1e1e",
        OutputKind.STDOUT: "#1e1e1e",
        OutputKind.STDERR: "#c72e2e",
        OutputKind.SYSTEM: "#6a737d",
        OutputKind.AI: "#8b3d8f",
        OutputKind.PROMPT: "#0b7a63",
    },
}

_MODS = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.ShiftModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.MetaModifier
)
CTRL = Qt.KeyboardModifier.ControlModifier
CTRL_SHIFT = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier


def key_mods(event: QKeyEvent) -> Qt.KeyboardModifier:
    """Modifiers that matter for shortcuts (drops the keypad flag so numpad Enter works)."""
    return event.modifiers() & _MODS


# Tried in order when the configured family is not installed.
FALLBACK_MONO_FAMILIES = ("DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono", "FreeMono")


def resolve_font(family: str, size: int) -> QFont:
    """The configured family if installed, else a known monospace family, else the system one.

    Checks installation rather than QFontInfo.fixedPitch(): fontconfig reports some real
    monospace fonts (e.g. Noto Sans Mono) as proportional.
    """
    installed = {f.casefold(): f for f in QFontDatabase.families()}
    for candidate in (family, *FALLBACK_MONO_FAMILIES):
        if candidate.casefold() in installed:
            font = QFont(installed[candidate.casefold()], size)
            font.setStyleHint(QFont.StyleHint.TypeWriter)
            return font
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setPointSize(size)
    return font


def current_user() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "user"


def current_host() -> str:
    return socket.gethostname().split(".")[0] or "localhost"


def format_prompt(user: str, host: str, cwd: Path, home: Path) -> str:
    """`user@host:~/path $`, with the home dir shown as ~ (like bash's \\u@\\h:\\w)."""
    shown = str(cwd)
    if home != Path(home.anchor):
        try:
            rel = cwd.relative_to(home)
        except ValueError:
            pass
        else:
            shown = "~" if rel == Path(".") else f"~/{rel.as_posix()}"
    return f"{user}@{host}:{shown} $"


class TerminalView(QPlainTextEdit):
    """Read-only output. Keystrokes other than scrolling and copy go to the command input."""

    copy_requested = Signal()

    def __init__(self, theme: str, scrollback_lines: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setMaximumBlockCount(scrollback_lines)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._key_target: QWidget | None = None
        colors = THEMES[theme]
        self._formats: dict[OutputKind, QTextCharFormat] = {}
        for kind in OutputKind:
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(colors[kind]))
            self._formats[kind] = fmt

    def set_key_target(self, widget: QWidget) -> None:
        self._key_target = widget

    def append(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        """Insert raw text at the end (for streamed chunks). Keeps the view pinned if at bottom."""
        bar = self.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 2
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text, self._formats[OutputKind(kind)])
        if at_bottom:
            bar.setValue(bar.maximum())

    def append_line(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        """Append text as its own line."""
        self.append(text if self.document().isEmpty() else "\n" + text, kind)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        mods, key = key_mods(event), event.key()
        if mods == CTRL_SHIFT and key == Qt.Key.Key_C:
            self.copy_requested.emit()
            return
        if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) or (
            mods == CTRL and key in (Qt.Key.Key_Home, Qt.Key.Key_End)
        ):
            super().keyPressEvent(event)
            return
        if self._key_target is not None:
            self._key_target.setFocus()
            QApplication.sendEvent(self._key_target, event)


class CommandInput(QLineEdit):
    """Single-line input with terminal keys and in-memory command history."""

    submitted = Signal(str)
    stop_requested = Signal()
    clear_requested = Signal()
    copy_requested = Signal()
    eof_requested = Signal()
    tab_pressed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._history: list[str] = []
        self._index = 0  # == len(history) means "at the draft line"
        self._draft = ""

    @property
    def history(self) -> list[str]:
        return list(self._history)

    def add_history(self, command: str) -> None:
        if command.strip() and (not self._history or self._history[-1] != command):
            self._history.append(command)
        self._index = len(self._history)
        self._draft = ""

    def history_prev(self) -> None:
        if self._index == 0:
            return
        if self._index == len(self._history):
            self._draft = self.text()
        self._index -= 1
        self.setText(self._history[self._index])

    def history_next(self) -> None:
        if self._index >= len(self._history):
            return
        self._index += 1
        at_draft = self._index == len(self._history)
        self.setText(self._draft if at_draft else self._history[self._index])

    def submit(self) -> None:
        command = self.text()
        self.add_history(command)
        self.clear()
        self.submitted.emit(command)

    def paste_single_line(self) -> None:
        text = QGuiApplication.clipboard().text()
        if text:
            self.insert(" ".join(text.splitlines()))

    def event(self, event: QEvent) -> bool:
        # Tab would otherwise move focus before keyPressEvent sees it; reserved for completion.
        if event.type() == QEvent.Type.KeyPress and event.key() in (  # type: ignore[attr-defined]
            Qt.Key.Key_Tab,
            Qt.Key.Key_Backtab,
        ):
            self.tab_pressed.emit()
            return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        mods, key = key_mods(event), event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not mods:
            self.submit()
        elif key == Qt.Key.Key_Up and not mods:
            self.history_prev()
        elif key == Qt.Key.Key_Down and not mods:
            self.history_next()
        elif mods == CTRL and key == Qt.Key.Key_C:
            self.stop_requested.emit()
        elif mods == CTRL and key == Qt.Key.Key_L:
            self.clear_requested.emit()
        elif mods == CTRL and key == Qt.Key.Key_D:
            if self.text():
                self.del_()
            else:
                self.eof_requested.emit()
        elif mods == CTRL_SHIFT and key == Qt.Key.Key_C:
            self.copy_requested.emit()
        elif mods == CTRL_SHIFT and key == Qt.Key.Key_V:
            self.paste_single_line()
        else:
            super().keyPressEvent(event)
