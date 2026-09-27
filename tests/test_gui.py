"""Main window and terminal widgets (pytest-qt, offscreen)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontDatabase, QFontInfo, QFontMetrics, QGuiApplication

from somaari_ai.config import AppConfig
from somaari_ai.gui.main_window import DEMO_COMMAND, MainWindow, RunState
from somaari_ai.gui.terminal_view import OutputKind, format_prompt, resolve_font

CTRL = Qt.KeyboardModifier.ControlModifier
CTRL_SHIFT = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier


@pytest.fixture
def window(qtbot):
    win = MainWindow(AppConfig())
    qtbot.addWidget(win)
    win.show()
    return win


def type_command(qtbot, win, text):
    qtbot.keyClicks(win.input, text)
    qtbot.keyClick(win.input, Qt.Key.Key_Return)


def test_window_opens_idle(window):
    assert window.isVisible()
    assert window.windowTitle() == "somaari-ai"
    assert window.status_label.text() == "Idle"
    assert window.ai_label.text() == "AI: Jev offline"
    assert not window.stop_button.isEnabled()
    assert window.output.isReadOnly()
    assert window.prompt_label.text().endswith(" $")


def test_scrollback_from_config(qtbot):
    win = MainWindow(AppConfig.model_validate({"terminal": {"scrollback_lines": 150}}))
    qtbot.addWidget(win)
    assert win.output.maximumBlockCount() == 150
    for i in range(400):
        win.output.append_line(f"line {i}")
    assert win.output.document().blockCount() == 150
    assert win.output.toPlainText().endswith("line 399")


def test_enter_echoes_command(qtbot, window):
    submitted = []
    window.command_submitted.connect(submitted.append)
    type_command(qtbot, window, "ls -la")
    text = window.output.toPlainText()
    assert f"{window.prompt_label.text()} ls -la" in text
    assert text.endswith("\nls -la")
    assert window.input.text() == ""
    assert submitted == ["ls -la"]


def test_run_button_submits(qtbot, window):
    qtbot.keyClicks(window.input, "pwd")
    qtbot.mouseClick(window.run_button, Qt.MouseButton.LeftButton)
    assert window.output.toPlainText().endswith("\npwd")


def test_history_navigation(qtbot, window):
    for cmd in ("one", "two", "two", "three"):
        type_command(qtbot, window, cmd)
    assert window.input.history == ["one", "two", "three"]  # consecutive duplicate dropped

    qtbot.keyClicks(window.input, "draft")
    qtbot.keyClick(window.input, Qt.Key.Key_Up)
    assert window.input.text() == "three"
    qtbot.keyClick(window.input, Qt.Key.Key_Up)
    qtbot.keyClick(window.input, Qt.Key.Key_Up)
    qtbot.keyClick(window.input, Qt.Key.Key_Up)  # stays at oldest
    assert window.input.text() == "one"
    qtbot.keyClick(window.input, Qt.Key.Key_Down)
    assert window.input.text() == "two"
    qtbot.keyClick(window.input, Qt.Key.Key_Down)
    qtbot.keyClick(window.input, Qt.Key.Key_Down)
    assert window.input.text() == "draft"  # back to what was being typed
    qtbot.keyClick(window.input, Qt.Key.Key_Down)
    assert window.input.text() == "draft"


def test_ctrl_l_clears(qtbot, window):
    type_command(qtbot, window, "echo hi")
    assert window.output.toPlainText()
    qtbot.keyClick(window.input, Qt.Key.Key_L, CTRL)
    assert window.output.toPlainText() == ""


def test_ctrl_c_emits_stop(qtbot, window):
    with qtbot.waitSignal(window.stop_requested, timeout=1000):
        qtbot.keyClick(window.input, Qt.Key.Key_C, CTRL)


def test_ctrl_d_closes_only_on_empty_line(qtbot, window):
    qtbot.keyClicks(window.input, "ab")
    qtbot.keyClick(window.input, Qt.Key.Key_Home)
    qtbot.keyClick(window.input, Qt.Key.Key_D, CTRL)  # deletes char under cursor
    assert window.input.text() == "b"
    assert window.isVisible()
    window.input.clear()
    qtbot.keyClick(window.input, Qt.Key.Key_D, CTRL)
    assert not window.isVisible()


def test_tab_is_reserved(qtbot, window):
    window.input.setFocus()
    qtbot.keyClicks(window.input, "ab")
    with qtbot.waitSignal(window.input.tab_pressed, timeout=1000):
        qtbot.keyClick(window.input, Qt.Key.Key_Tab)
    assert window.input.text() == "ab"
    assert window.focusWidget() is window.input


def test_copy_and_paste(qtbot, window):
    clipboard = QGuiApplication.clipboard()
    window.output.clear()
    window.output.append_line("copy me")
    window.output.selectAll()
    qtbot.keyClick(window.input, Qt.Key.Key_C, CTRL_SHIFT)
    assert clipboard.text() == "copy me"

    clipboard.setText("echo a\necho b")
    qtbot.keyClick(window.input, Qt.Key.Key_V, CTRL_SHIFT)
    assert window.input.text() == "echo a echo b"  # single line: newlines become spaces


def test_typing_in_output_goes_to_input(qtbot, window):
    window.output.setFocus()
    qtbot.keyClicks(window.output, "xy")
    assert window.input.text() == "xy"


def test_coloured_spans(window):
    view = window.output
    view.clear()
    view.append_line("err", OutputKind.STDERR)
    view.append_line("note", OutputKind.AI)
    block = view.document().firstBlock()
    err_color = block.begin().fragment().charFormat().foreground().color()
    ai_color = block.next().begin().fragment().charFormat().foreground().color()
    assert err_color != ai_color
    assert view.toPlainText() == "err\nnote"


def test_settings_button_opens_placeholder(qtbot, window):
    qtbot.mouseClick(window.settings_button, Qt.MouseButton.LeftButton)
    assert window.settings_dialog is not None
    assert window.settings_dialog.isVisible()
    window.settings_dialog.reject()


def test_ai_status(window):
    window.set_ai_status(True)
    assert window.ai_label.text() == "AI: Jev ok"
    window.set_ai_status(False)
    assert window.ai_label.text() == "AI: Jev offline"


def test_demo_job_does_not_block_event_loop(qtbot, window):
    window.demo_duration_s = 0.6
    ticks = []
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start()

    started = time.monotonic()
    type_command(qtbot, window, DEMO_COMMAND)
    assert time.monotonic() - started < 0.3  # submit returned without waiting for the job
    assert window.run_state is RunState.RUNNING
    assert window.status_label.text() == "Running"
    assert window.stop_button.isEnabled()

    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=5000)
    timer.stop()
    ticks_during_job = [t for t in ticks if t < started + 0.6]
    assert len(ticks_during_job) >= 10
    assert "demo line 6/6" in window.output.toPlainText()
    assert window.status_label.text() == "Idle"
    assert not window.stop_button.isEnabled()


def test_stop_cancels_demo_job(qtbot, window):
    type_command(qtbot, window, DEMO_COMMAND)  # default 3 s
    assert window.run_state is RunState.RUNNING
    qtbot.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=1500)
    assert "demo job stopped" in window.output.toPlainText()


def test_second_demo_refused_while_running(qtbot, window):
    type_command(qtbot, window, DEMO_COMMAND)
    type_command(qtbot, window, DEMO_COMMAND)
    assert "a job is already running" in window.output.toPlainText()
    window.stop_requested.emit()
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=1500)


def test_close_while_running_stops_job(qtbot, window):
    type_command(qtbot, window, DEMO_COMMAND)
    job = window._job
    window.close()
    assert job.is_cancelled
    assert window.pool._pool.activeThreadCount() == 0  # closeEvent waited for the job


@pytest.mark.parametrize(
    ("cwd", "expected"),
    [
        ("/home/pi", "pi@box:~ $"),
        ("/home/pi/code/x", "pi@box:~/code/x $"),
        ("/home/pilot", "pi@box:/home/pilot $"),
        ("/etc", "pi@box:/etc $"),
    ],
)
def test_format_prompt(cwd, expected):
    assert format_prompt("pi", "box", Path(cwd), Path("/home/pi")) == expected


def test_prompt_uses_real_home(qtbot, window, isolated_home):
    window.set_cwd(isolated_home / "projects")
    assert window.prompt_label.text().endswith(":~/projects $")


def test_missing_font_falls_back_to_monospace(qtbot):
    font = resolve_font("NoSuchFontFamily-xyz", 13)
    assert font.pointSize() == 13
    assert QFontInfo(font).family() != "NoSuchFontFamily-xyz"
    metrics = QFontMetrics(font)
    assert metrics.horizontalAdvance("iiii") == metrics.horizontalAdvance("MMMM")


def test_installed_font_is_used(qtbot):
    family = QFontDatabase.families()[0]
    assert resolve_font(family, 10).family() == family
