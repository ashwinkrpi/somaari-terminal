"""Terminal-looking widgets: the read-only output area and the single-line command input."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QWidget

from somaari_terminal.ansi import AnsiParser, CarriageReturn
from somaari_terminal.output import (  # noqa: F401 (re-exported: the GUI's historical home)
    OutputKind,
    current_host,
    current_user,
    display_path,
    format_prompt,
)

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "background": "#1e1e1e",
        "input_background": "#252526",
        "border": "#3c3c3c",
        "foreground": "#d4d4d4",
        OutputKind.STDOUT: "#d4d4d4",
        OutputKind.STDERR: "#f14c4c",
        OutputKind.SYSTEM: "#808890",
        OutputKind.WARNING: "#d7ba7d",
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
        OutputKind.WARNING: "#8a6100",
        OutputKind.AI: "#8b3d8f",
        OutputKind.PROMPT: "#0b7a63",
    },
}

# ANSI colours 0–15 (black, red, green, yellow, blue, magenta, cyan, white, then bright).
ANSI_PALETTES: dict[str, list[str]] = {
    "dark": [
        "#3b3b3b",
        "#cd3131",
        "#0dbc79",
        "#e5e510",
        "#2472c8",
        "#bc3fbc",
        "#11a8cd",
        "#e5e5e5",
        "#8a8a8a",
        "#f14c4c",
        "#23d18b",
        "#f5f543",
        "#3b8eea",
        "#d670d6",
        "#29b8db",
        "#ffffff",
    ],
    "light": [
        "#000000",
        "#cd3131",
        "#00a060",
        "#949800",
        "#0451a5",
        "#bc05bc",
        "#0598bc",
        "#555555",
        "#666666",
        "#cd3131",
        "#14ce14",
        "#b5ba00",
        "#0451a5",
        "#bc05bc",
        "#0598bc",
        "#a5a5a5",
    ],
}

_MODS = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.ShiftModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.MetaModifier
)
CTRL = Qt.KeyboardModifier.ControlModifier
CTRL_SHIFT = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
ALT = Qt.KeyboardModifier.AltModifier


_NAV_KEYS = frozenset(
    {
        Qt.Key.Key_Left,
        Qt.Key.Key_Right,
        Qt.Key.Key_Up,
        Qt.Key.Key_Down,
        Qt.Key.Key_Home,
        Qt.Key.Key_End,
        Qt.Key.Key_PageUp,
        Qt.Key.Key_PageDown,
    }
)

# Pressing Shift/Ctrl/... on its own (the first half of Shift+Arrow) must not steal focus.
_MODIFIER_KEYS = frozenset(
    {
        Qt.Key.Key_Shift,
        Qt.Key.Key_Control,
        Qt.Key.Key_Alt,
        Qt.Key.Key_AltGr,
        Qt.Key.Key_Meta,
        Qt.Key.Key_Super_L,
        Qt.Key.Key_Super_R,
        Qt.Key.Key_CapsLock,
        Qt.Key.Key_NumLock,
    }
)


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


class TerminalView(QPlainTextEdit):
    """Read-only output. Navigation, selection and copy keys act here; other keys go to the input.

    append_link() adds clickable lines (the chooser); a click emits link_activated(href).
    """

    copy_requested = Signal()
    link_activated = Signal(str)
    leave_requested = Signal()  # Esc: back to the command box

    def __init__(self, theme: str, scrollback_lines: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setMaximumBlockCount(scrollback_lines)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        # Caret + Shift-selection from the keyboard as well as the mouse.
        self.setTextInteractionFlags(
            self.textInteractionFlags() | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._key_target: QWidget | None = None
        self._colors = THEMES[theme]
        self._palette = ANSI_PALETTES[theme]
        self._formats: dict[tuple[OutputKind, int | None, bool], QTextCharFormat] = {}
        self._parsers: dict[OutputKind, AnsiParser] = {}
        self._overwrite_line = False  # a \r was seen: the next text replaces the current line
        self.viewport().setMouseTracking(True)  # hand cursor over links (event-driven, no timer)

    def set_key_target(self, widget: QWidget) -> None:
        self._key_target = widget

    def char_format(
        self, kind: OutputKind, fg: int | None = None, bold: bool = False
    ) -> QTextCharFormat:
        if type(kind) is not OutputKind:
            kind = OutputKind(kind)
        key = (kind, fg, bold)
        fmt = self._formats.get(key)
        if fmt is None:
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(self._palette[fg] if fg is not None else self._colors[kind]))
            if bold:
                fmt.setFontWeight(QFont.Weight.Bold)
            self._formats[key] = fmt
        return fmt

    def _insert(self, text: str, fmt: QTextCharFormat) -> None:
        # A separate cursor: the user's caret/selection is not ours to move. One that sits at the
        # very end would be pushed along by the insert, so it is put back afterwards.
        user = self.textCursor()
        end = self.document().characterCount() - 1
        at_end = user.position() == end or user.anchor() == end
        anchor, position = user.anchor(), user.position()
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if self._overwrite_line:
            self._overwrite_line = False
            if not text.startswith("\n"):
                cursor.movePosition(
                    QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor
                )
                cursor.removeSelectedText()
        cursor.insertText(text, fmt)
        if at_end and anchor != position:
            keep = QTextCursor(self.document())
            keep.setPosition(anchor)
            keep.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
            blocked = self.blockSignals(True)  # no scrolling to the caret
            self.setTextCursor(keep)
            self.blockSignals(blocked)

    def _pinned(self) -> Callable[[], None]:
        """Call before inserting; call the result after to stay pinned if we were at the bottom."""
        bar = self.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 2
        return lambda: bar.setValue(bar.maximum()) if at_bottom else None

    def append(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        """Insert plain text at the end. Keeps the view pinned if it was at the bottom."""
        repin = self._pinned()
        self._overwrite_line = False
        self._insert(text, self.char_format(kind))
        repin()

    def append_line(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        """Append text as its own line (starts a new line unless already at a line start)."""
        self.append(text if self.at_line_start() else "\n" + text, kind)

    def append_link(self, text: str, href: str, kind: OutputKind = OutputKind.SYSTEM) -> None:
        """Append a clickable line; clicking it emits link_activated(href)."""
        fmt = QTextCharFormat(self.char_format(kind))
        fmt.setAnchor(True)
        fmt.setAnchorHref(href)
        fmt.setFontUnderline(True)
        repin = self._pinned()
        self._overwrite_line = False
        if not self.at_line_start():
            self._insert("\n", self.char_format(kind))
        self._insert(text, fmt)
        self._insert("\n", self.char_format(kind))  # following text never extends the link
        repin()

    def at_line_start(self) -> bool:
        return self.document().isEmpty() or self.document().lastBlock().text() == ""

    def feed(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        """Insert streamed program output: ANSI colours applied, \r redraws the current line."""
        kind = OutputKind(kind)
        parser = self._parsers.setdefault(kind, AnsiParser())
        self._render(parser.feed(text), kind)

    def end_stream(self) -> None:
        """A command finished: flush held-back bytes and reset colour state."""
        for kind, parser in self._parsers.items():
            self._render(parser.flush(), kind)
        self._parsers.clear()
        self._overwrite_line = False

    def _render(self, tokens: list, kind: OutputKind) -> None:
        if not tokens:
            return
        repin = self._pinned()
        doc = self.document()
        user = self.textCursor()
        anchor, position = user.anchor(), user.position()
        at_end = False
        if anchor != position:
            end = doc.characterCount() - 1
            at_end = position == end or anchor == end

        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        # One edit block per batch: the document is laid out (and scrollback trimmed) once, not
        # once per colour span. Coloured output was ~10x slower on the Pi without it.
        cursor.beginEditBlock()
        char_format = self.char_format
        line_buf: list[tuple[str, int | None, bool]] = []
        pending_cr = False

        def clear_current_line() -> None:
            cursor.movePosition(
                QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor
            )
            cursor.removeSelectedText()

        def flush_buf() -> None:
            if not line_buf:
                return
            if self._overwrite_line:
                self._overwrite_line = False
                if not line_buf[0][0].startswith("\n"):
                    clear_current_line()
            for t_text, fg, bold in line_buf:
                cursor.insertText(t_text, char_format(kind, fg, bold))
            line_buf.clear()

        for token in tokens:
            if isinstance(token, CarriageReturn):
                pending_cr = True
                continue
            txt = token.text
            if pending_cr:
                pending_cr = False
                if not txt.startswith("\n"):
                    line_buf.clear()
                    self._overwrite_line = True
            if "\n" in txt:
                flush_buf()
                if self._overwrite_line:
                    self._overwrite_line = False
                    if not txt.startswith("\n"):
                        clear_current_line()
                cursor.insertText(txt, char_format(kind, token.fg, token.bold))
            elif line_buf and line_buf[-1][1] == token.fg and line_buf[-1][2] == token.bold:
                prev_txt, fg, bold = line_buf[-1]
                line_buf[-1] = (prev_txt + txt, fg, bold)
            else:
                line_buf.append((txt, token.fg, token.bold))

        flush_buf()
        if pending_cr:
            self._overwrite_line = True
        cursor.endEditBlock()

        if at_end:
            max_pos = max(doc.characterCount() - 1, 0)
            keep = QTextCursor(doc)
            keep.setPosition(min(anchor, max_pos))
            keep.setPosition(min(position, max_pos), QTextCursor.MoveMode.KeepAnchor)
            blocked = self.blockSignals(True)  # no scrolling to the caret
            self.setTextCursor(keep)
            self.blockSignals(blocked)
        repin()

    def clear(self) -> None:
        super().clear()
        self._overwrite_line = False

    def columns_rows(self) -> tuple[int, int]:
        """How many characters fit in the visible area (for the PTY window size)."""
        metrics = QFontMetrics(self.font())
        width = max(metrics.horizontalAdvance("M"), 1)
        height = max(metrics.lineSpacing(), 1)
        view = self.viewport().size()
        return max(view.width() // width, 20), max(view.height() // height, 5)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        on_link = bool(self.anchorAt(event.position().toPoint()))
        shape = Qt.CursorShape.PointingHandCursor if on_link else Qt.CursorShape.IBeamCursor
        self.viewport().setCursor(shape)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        href = self.anchorAt(event.position().toPoint())
        selecting = self.textCursor().hasSelection()
        super().mouseReleaseEvent(event)
        if href and event.button() == Qt.MouseButton.LeftButton and not selecting:
            self.link_activated.emit(href)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        mods, key = key_mods(event), event.key()
        if key in _MODIFIER_KEYS:
            return
        if mods == CTRL_SHIFT and key == Qt.Key.Key_C:
            self.copy_requested.emit()
            return
        if mods == CTRL and key == Qt.Key.Key_Insert:
            self.copy_requested.emit()
            return
        if mods == CTRL and key == Qt.Key.Key_C:
            if self.textCursor().hasSelection():
                self.copy_requested.emit()
            return  # never stops a running command from here
        if mods == CTRL and key == Qt.Key.Key_A:
            self.selectAll()
            return
        if key == Qt.Key.Key_Escape and not mods:
            self.leave_requested.emit()
            return
        if key in _NAV_KEYS and not mods & (ALT | Qt.KeyboardModifier.MetaModifier):
            super().keyPressEvent(event)
            return
        if self._key_target is not None:
            self._key_target.setFocus()
            QApplication.sendEvent(self._key_target, event)


class CommandInput(QLineEdit):
    """Single-line input with terminal keys and command recall (saved by the window)."""

    submitted = Signal(str)
    stop_requested = Signal()
    clear_requested = Signal()
    copy_requested = Signal()
    eof_requested = Signal()
    tab_pressed = Signal()  # the window completes paths/commands (completion.py)
    choice_selected = Signal(int)  # 1–9 pressed on an empty line while a chooser is open
    edit_requested = Signal()  # Alt+E: put the last AI proposal into the input
    history_added = Signal(str)  # a command was added to recall (for saving)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._history: list[str] = []
        self._index = 0  # == len(history) means "at the draft line"
        self._draft = ""
        self.max_history = (
            1000  # recall entries kept in memory (the window sets history.max_commands)
        )
        self.choice_count = 0  # options in the open chooser; 0 = digits are just typed
        self._stdin_mode = False  # a command is running: lines go to it, not to the router

    @property
    def history(self) -> list[str]:
        return list(self._history)

    def set_history(self, entries: list[str]) -> None:
        """Replace recall with saved entries (oldest first), e.g. from the shell's history file."""
        self._history = [e for e in entries if e.strip()][-max(self.max_history, 1) :]
        self._index = len(self._history)
        self._draft = ""

    def add_history(self, command: str) -> None:
        if command.strip() and (not self._history or self._history[-1] != command):
            self._history.append(command)
            del self._history[: -max(self.max_history, 1)]  # oldest go first, like the file
            self.history_added.emit(command)
        self._index = len(self._history)
        self._draft = ""

    @property
    def stdin_mode(self) -> bool:
        return self._stdin_mode

    @property
    def secret(self) -> bool:
        return self.echoMode() is QLineEdit.EchoMode.Password

    def set_stdin_mode(self, on: bool) -> None:
        """While a command runs, Enter types the line into it: no recall, history or completion."""
        self._stdin_mode = on
        if not on:
            self.set_secret(False)
        self.setPlaceholderText("input to the running command" if on else "")

    def set_secret(self, on: bool) -> None:
        """Mask the line while the running command reads a password (sudo, su, passwd)."""
        if on == self.secret:
            return
        self.clear()  # never carry typed text into or out of a password field
        self.setEchoMode(QLineEdit.EchoMode.Password if on else QLineEdit.EchoMode.Normal)
        if on:
            self.setPlaceholderText("password (not shown or saved)")
        else:
            self.set_stdin_mode(self._stdin_mode)  # restore that placeholder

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
        if not self._stdin_mode:  # input to a running command (a password…) is never recalled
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
            if not self._stdin_mode:
                self.tab_pressed.emit()
            return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        mods, key = key_mods(event), event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not mods:
            self.submit()
        elif self._stdin_mode and not mods and key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            pass  # no recall into a running command's input
        elif (
            not self._stdin_mode
            and not mods
            and not self.text()
            and Qt.Key.Key_1 <= key <= Qt.Key.Key_9
            and key - Qt.Key.Key_0 <= self.choice_count
        ):
            self.choice_selected.emit(key - Qt.Key.Key_0)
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
        elif mods == ALT and key == Qt.Key.Key_E:
            self.edit_requested.emit()
        else:
            super().keyPressEvent(event)
