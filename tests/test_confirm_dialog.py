"""ConfirmDialog: Cancel is the default, Enter never approves, blocked commands can't run."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from somaari_ai.config import SecurityConfig
from somaari_ai.gui.confirm_dialog import ConfirmDialog, visible_command
from somaari_ai.security import SecurityContext, Verdict, validate

HOME = Path("/home/tester")


def result_for(command, origin="user"):
    ctx = SecurityContext(cwd=HOME, env={"HOME": str(HOME)}, config=SecurityConfig(), home=HOME)
    return validate(command, origin, ctx)


@pytest.fixture
def open_dialog(qtbot):
    def make(command, origin="user"):
        dialog = ConfirmDialog(result_for(command, origin))
        qtbot.addWidget(dialog)
        dialog.open()
        qtbot.waitExposed(dialog)
        return dialog

    return make


def finished_code(qtbot, dialog, action):
    with qtbot.waitSignal(dialog.finished, timeout=2000) as blocker:
        action()
    return blocker.args[0]


def test_confirm_shows_origin_command_and_reasons(open_dialog):
    dialog = open_dialog("sudo reboot")
    assert dialog.result.verdict is Verdict.CONFIRM
    assert dialog.windowTitle() == "Run this command?"
    assert dialog.origin_label.text() == "Typed by you"
    assert dialog.command_view.toPlainText() == "sudo reboot"
    assert dialog.command_view.isReadOnly()
    assert dialog.command_view.font().styleHint() == dialog.command_view.font().StyleHint.Monospace
    assert "• runs as root (sudo)" in dialog.reasons_label.text()
    assert "• restarts the Pi" in dialog.reasons_label.text()
    assert dialog.run_button is not None and dialog.run_button.text() == "Run once"
    assert dialog.cancel_button.text() == "Cancel"


def test_ai_origin_label(open_dialog):
    assert open_dialog("touch x", origin="ai").origin_label.text() == "Proposed by AI"


def test_cancel_is_default_and_focused(open_dialog):
    dialog = open_dialog("rm -rf build")
    assert dialog.cancel_button.isDefault()
    assert not dialog.run_button.isDefault()
    assert not dialog.run_button.autoDefault()
    # offscreen windows never activate, so check the dialog's own focus child
    assert dialog.focusWidget() is dialog.cancel_button


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape])
def test_keys_never_approve(qtbot, open_dialog, key):
    dialog = open_dialog("rm -rf build")
    code = finished_code(qtbot, dialog, lambda: qtbot.keyClick(dialog, key))
    assert code == ConfirmDialog.DialogCode.Rejected


def test_enter_with_run_button_focused_still_cancels(qtbot, open_dialog):
    dialog = open_dialog("rm -rf build")
    dialog.run_button.setFocus()
    code = finished_code(
        qtbot, dialog, lambda: qtbot.keyClick(dialog.run_button, Qt.Key.Key_Return)
    )
    assert code == ConfirmDialog.DialogCode.Rejected


def test_run_once_click_approves(qtbot, open_dialog):
    dialog = open_dialog("rm -rf build")
    code = finished_code(
        qtbot, dialog, lambda: qtbot.mouseClick(dialog.run_button, Qt.MouseButton.LeftButton)
    )
    assert code == ConfirmDialog.DialogCode.Accepted


def test_cancel_click_rejects(qtbot, open_dialog):
    dialog = open_dialog("rm -rf build")
    code = finished_code(
        qtbot, dialog, lambda: qtbot.mouseClick(dialog.cancel_button, Qt.MouseButton.LeftButton)
    )
    assert code == ConfirmDialog.DialogCode.Rejected


def test_blocked_has_no_run_button(open_dialog):
    dialog = open_dialog("rm -rf /")
    assert dialog.blocked
    assert dialog.run_button is None
    assert dialog.windowTitle() == "Command blocked"
    assert "blocked and cannot be run" in dialog.heading.text()
    assert dialog.cancel_button.text() == "Close"
    labels = [b.text() for b in dialog.findChildren(QPushButton)]
    assert labels == ["Close"]
    assert "• recursive delete of / (protected path)" in dialog.reasons_label.text()


def test_reasons_are_plain_text(open_dialog):
    dialog = open_dialog("<b>x</b> && rm -rf build")
    assert dialog.reasons_label.textFormat() == Qt.TextFormat.PlainText


def test_invisible_characters_are_shown():
    assert visible_command("ls\x1b[2J") == "ls\\u001b[2J"
    assert visible_command("r​m -rf x") == "r\\u200bm -rf x"
    assert visible_command("ls -la\nrm x") == "ls -la\nrm x"


def test_dialog_is_window_modal(open_dialog):
    assert open_dialog("sudo ls").windowModality() == Qt.WindowModality.WindowModal
