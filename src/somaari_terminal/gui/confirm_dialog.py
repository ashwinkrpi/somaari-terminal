"""Confirmation dialog for commands the security policy won't run silently.

Shows who proposed the command, its exact text in monospace, and the policy's reasons.
Confirm: "Run once" / "Cancel", with Cancel the default and focused; Enter/Return never
approves. Keys: Alt+R runs once (a deliberate chord), Alt+C or Esc cancels.
Block: the reasons and a Close button only (Alt+C / Esc); there is no way to run it from here.
"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics, QKeyEvent, QShowEvent
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from somaari_terminal.security import ValidationResult, Verdict

_MODIFIERS = (
    Qt.KeyboardModifier.ShiftModifier
    | Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.MetaModifier
)
ORIGIN_LABELS = {"user": "Typed by you", "ai": "Proposed by AI"}
_INVISIBLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏ -‮⁠-⁤﻿]")


def visible_command(command: str) -> str:
    """The command with control and invisible characters shown as escapes, so what you read
    is what runs."""
    return _INVISIBLE.sub(lambda m: f"\\u{ord(m.group()):04x}", command)


class ConfirmDialog(QDialog):
    def __init__(
        self, result: ValidationResult, parent: QWidget | None = None, font: QFont | None = None
    ):
        super().__init__(parent)
        self.result = result
        self.blocked = result.verdict is Verdict.BLOCK
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowTitle("Command blocked" if self.blocked else "Run this command?")
        self.setMinimumWidth(480)

        self.heading = QLabel(
            "This command is blocked and cannot be run."
            if self.blocked
            else "This command needs your confirmation before it runs."
        )
        self.origin_label = QLabel(ORIGIN_LABELS[result.origin])
        self.origin_label.setObjectName("origin")

        self.command_view = QPlainTextEdit(visible_command(result.command))
        self.command_view.setReadOnly(True)
        self.command_view.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # select/copy, not a tab stop
        mono = QFont(font) if font is not None else QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.command_view.setFont(mono)
        lines = min(max(result.command.count("\n") + 1, 1), 6)
        self.command_view.setFixedHeight(QFontMetrics(mono).lineSpacing() * lines + 16)

        self.reasons_label = QLabel("\n".join(f"• {r}" for r in result.reasons) or "• (no reason)")
        self.reasons_label.setTextFormat(Qt.TextFormat.PlainText)  # reasons quote command text
        self.reasons_label.setWordWrap(True)

        buttons = QDialogButtonBox()
        # "&" = underlined mnemonic: Alt+C / Alt+R (also handled in keyPressEvent).
        self.cancel_button = QPushButton("&Close" if self.blocked else "&Cancel")
        self.cancel_button.setToolTip("Alt+C or Esc")
        buttons.addButton(self.cancel_button, QDialogButtonBox.ButtonRole.RejectRole)
        self.run_button: QPushButton | None = None
        if not self.blocked:
            self.run_button = QPushButton("&Run once")
            self.run_button.setToolTip("Alt+R")
            self.run_button.setAutoDefault(False)
            self.run_button.setDefault(False)
            buttons.addButton(self.run_button, QDialogButtonBox.ButtonRole.AcceptRole)
            self.run_button.clicked.connect(self.accept)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.setDefault(True)
        self.cancel_button.clicked.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addWidget(self.origin_label)
        layout.addWidget(self.command_view)
        layout.addWidget(QLabel("Why:"))
        layout.addWidget(self.reasons_label)
        layout.addWidget(buttons)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        self.cancel_button.setFocus()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        # Enter/Return never approves, whatever has focus: approving takes a deliberate click,
        # Alt+R, or Space on a focused "Run once".
        key = event.key()
        alt_only = event.modifiers() & _MODIFIERS == Qt.KeyboardModifier.AltModifier
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.reject()
        elif alt_only and key == Qt.Key.Key_R and self.run_button is not None:
            self.run_button.click()
        elif alt_only and key == Qt.Key.Key_C:
            self.cancel_button.click()
        else:
            super().keyPressEvent(event)
