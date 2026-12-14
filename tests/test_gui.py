"""Main window and terminal widgets (pytest-qt, offscreen)."""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

import pytest
from generator_fakes import FakeProvider, err, fake_generator, proposal_json
from jev_fakes import TEST_KEY, FakeClassifier, decision, target
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import (
    QFont,
    QFontDatabase,
    QFontInfo,
    QFontMetrics,
    QGuiApplication,
    QTextCursor,
)

from somaari_terminal.ai.jev_client import JevBadResponse, JevOffline
from somaari_terminal.config import AppConfig, get_config
from somaari_terminal.gui import main_window as main_window_mod
from somaari_terminal.gui.main_window import AiStatus, MainWindow, RunState
from somaari_terminal.gui.terminal_view import OutputKind, format_prompt, resolve_font

CTRL = Qt.KeyboardModifier.ControlModifier
CTRL_SHIFT = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier


@pytest.fixture(autouse=True)
def handoffs(monkeypatch):
    """Never open a real terminal window: record handoff launches instead."""
    calls = []
    monkeypatch.setattr(
        main_window_mod, "launch_in_terminal", lambda *a, **kw: calls.append((a, kw))
    )
    return calls


@pytest.fixture
def fake_installed(monkeypatch):
    """Pretend these programs are installed, whatever this machine has."""
    real_which = shutil.which
    installed = {"htop", "sudo", "apt", "python3", "code", "xdg-open", "gio"}

    def which(name, *args, **kwargs):
        return f"/usr/bin/{name}" if name in installed else real_which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", which)
    return installed


@pytest.fixture
def window(qtbot, isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    win = MainWindow(AppConfig.model_validate({"terminal": {"stop_grace_s": 0.3}}))
    qtbot.addWidget(win)
    win.show()
    yield win
    if win.run_state is not RunState.IDLE:
        win.stop_requested.emit()
        qtbot.waitUntil(lambda: win.run_state is RunState.IDLE, timeout=3000)


def type_command(qtbot, win, text):
    qtbot.keyClicks(win.input, text)
    qtbot.keyClick(win.input, Qt.Key.Key_Return)


def run_command(qtbot, win, text, timeout=5000):
    type_command(qtbot, win, text)
    qtbot.waitUntil(lambda: win.run_state is RunState.IDLE, timeout=timeout)
    return win.output.toPlainText()


def test_window_opens_idle(window):
    assert window.isVisible()
    assert window.windowTitle() == "somaari-terminal"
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


def test_enter_runs_command(qtbot, window):
    submitted = []
    window.command_submitted.connect(submitted.append)
    text = run_command(qtbot, window, "echo hello")
    assert f"{window.prompt_label.text()} echo hello\nhello\n[exit 0 · " in text
    assert window.input.text() == ""
    assert submitted == ["echo hello"]


def test_run_button_submits(qtbot, window, isolated_home):
    qtbot.keyClicks(window.input, "pwd")
    qtbot.mouseClick(window.run_button, Qt.MouseButton.LeftButton)
    assert window.output.toPlainText().endswith(f"\n{isolated_home}")


def test_history_navigation(qtbot, window):
    for cmd in ("export A=1", "pwd", "pwd", "help"):
        type_command(qtbot, window, cmd)
    # consecutive duplicate dropped
    assert window.input.history == ["export A=1", "pwd", "help"]

    qtbot.keyClicks(window.input, "draft")
    qtbot.keyClick(window.input, Qt.Key.Key_Up)
    assert window.input.text() == "help"
    qtbot.keyClick(window.input, Qt.Key.Key_Up)
    qtbot.keyClick(window.input, Qt.Key.Key_Up)
    qtbot.keyClick(window.input, Qt.Key.Key_Up)  # stays at oldest
    assert window.input.text() == "export A=1"
    qtbot.keyClick(window.input, Qt.Key.Key_Down)
    assert window.input.text() == "pwd"
    qtbot.keyClick(window.input, Qt.Key.Key_Down)
    qtbot.keyClick(window.input, Qt.Key.Key_Down)
    assert window.input.text() == "draft"  # back to what was being typed
    qtbot.keyClick(window.input, Qt.Key.Key_Down)
    assert window.input.text() == "draft"


def test_ctrl_l_clears(qtbot, window):
    type_command(qtbot, window, "pwd")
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


def test_tab_stays_in_the_input(qtbot, window):
    # Stage 10: Tab completes; with nothing to complete the text and focus stay put.
    window.input.setFocus()
    qtbot.keyClicks(window.input, "zqxjv")
    with qtbot.waitSignal(window.input.tab_pressed, timeout=1000):
        qtbot.keyClick(window.input, Qt.Key.Key_Tab)
    qtbot.wait(100)
    assert window.input.text() == "zqxjv"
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


def test_settings_button_opens_dialog(qtbot, window):
    qtbot.mouseClick(window.settings_button, Qt.MouseButton.LeftButton)
    assert window.settings_dialog is not None
    assert window.settings_dialog.isVisible()
    window.settings_dialog.reject()


def test_ai_status(window):
    window.set_ai_status(AiStatus.OK)
    assert window.ai_label.text() == "AI: Jev ok"
    assert window.ai_status is AiStatus.OK
    window.set_ai_status(AiStatus.OFFLINE)
    assert window.ai_label.text() == "AI: Jev offline"


def test_command_does_not_block_event_loop(qtbot, window):
    ticks = []
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start()

    started = time.monotonic()
    type_command(qtbot, window, "for i in 1 2 3; do echo line $i; sleep 0.2; done")
    assert time.monotonic() - started < 0.3  # submit returned without waiting for the command
    assert window.run_state is RunState.RUNNING
    assert window.stop_button.isEnabled()

    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=5000)
    timer.stop()
    assert len([t for t in ticks if t < started + 0.6]) >= 10
    text = window.output.toPlainText()
    assert "line 1\nline 2\nline 3\n[exit 0 · " in text
    assert window.status_label.text() == "Idle"
    assert not window.stop_button.isEnabled()


def test_output_streams_before_command_ends(qtbot, window):
    type_command(qtbot, window, "echo first; sleep 30")
    qtbot.waitUntil(lambda: "first" in window.output.toPlainText(), timeout=3000)
    assert window.run_state is RunState.RUNNING


def test_exit_code_and_stderr_colour(qtbot, window):
    text = run_command(qtbot, window, "echo oops >&2; exit 3")
    assert "oops\n[exit 3 · " in text
    view = window.output
    block = view.document().findBlock(text.rindex("oops"))  # the output, not the echo
    color = block.begin().fragment().charFormat().foreground().color()
    assert color == view.char_format(OutputKind.STDERR).foreground().color()
    assert color != view.char_format(OutputKind.STDOUT).foreground().color()


def test_ansi_colour_and_bold(qtbot, window):
    text = run_command(qtbot, window, r"printf 'a\033[1;31mRED\033[0mb\n'")
    assert "aREDb" in text
    view = window.output
    cursor = view.textCursor()
    cursor.setPosition(text.rindex("RED") + 1)  # the output, not the echo
    fmt = cursor.charFormat()
    assert fmt.foreground().color().name() == "#cd3131"
    assert fmt.fontWeight() == QFont.Weight.Bold


def test_carriage_return_redraws_line(qtbot, window):
    text = run_command(qtbot, window, r"printf '10%%\r50%%\r100%%\ndone\n'")
    output = text.split("\n", 2)[2]  # after the banner and the echoed command
    assert output.startswith("100%\ndone\n[exit 0")


def test_terminal_view_cr_and_newline_edge_cases(window):
    view = window.output
    view.clear()
    view.feed("50%\r")
    assert view.toPlainText() == "50%"
    view.feed("\ndone\n")
    assert view.toPlainText() == "50%\ndone\n"
    view.feed("a\r\x1b[32m\nb\n")
    assert view.toPlainText() == "50%\ndone\na\nb\n"
    view.feed("first\rsecond\rthird")
    view.end_stream()
    assert view.toPlainText() == "50%\ndone\na\nb\nthird"


def test_cd_updates_prompt_and_later_commands(qtbot, window, isolated_home):
    (isolated_home / "proj").mkdir()
    type_command(qtbot, window, "cd proj")
    assert window.prompt_label.text().endswith(":~/proj $")
    assert window.cwd == isolated_home / "proj"
    text = run_command(qtbot, window, "/bin/pwd")
    assert f"\n{isolated_home / 'proj'}\n[exit 0" in text
    type_command(qtbot, window, "cd -")
    assert window.prompt_label.text().endswith(":~ $")


def test_cd_error_shown(qtbot, window):
    type_command(qtbot, window, "cd nowhere")
    assert window.output.toPlainText().endswith("cd: no such file or directory: nowhere")


def test_export_affects_later_commands(qtbot, window):
    type_command(qtbot, window, "export GREETING='hi there'")
    text = run_command(qtbot, window, 'echo "[$GREETING]"')
    assert "[hi there]" in text
    type_command(qtbot, window, "unset GREETING")
    assert "\n[]\n" in run_command(qtbot, window, 'echo "[$GREETING]"')


def test_clear_and_exit_builtins(qtbot, window):
    type_command(qtbot, window, "clear")
    assert window.output.toPlainText() == ""
    type_command(qtbot, window, "exit")
    assert not window.isVisible()


def test_about_builtin_shows_block_and_copies_debug_info(qtbot, window):
    type_command(qtbot, window, "about")
    assert "Debug info" in window.output.toPlainText()
    clipboard = QGuiApplication.clipboard()
    clipboard.setText("")
    type_command(qtbot, window, "about copy")
    assert clipboard.text().startswith("[somaari debug info]\napp_name: somaari-terminal\n")
    assert "Debug info copied to the clipboard." in window.output.toPlainText()
    clipboard.setText("")


def test_startup_line_mentions_help_and_about(window):
    first = window.output.document().firstBlock().text()
    assert "`help` (F1)" in first and "`about`" in first


def test_about_button_and_f1_run_like_typed_commands(qtbot, window):
    assert window.about_button.text() == "&About"  # Alt+A
    assert "about copy" in window.about_button.toolTip()
    qtbot.mouseClick(window.about_button, Qt.MouseButton.LeftButton)
    assert "Debug info" in window.output.toPlainText()
    window.output.clear()
    qtbot.keyClick(window.input, Qt.Key.Key_F1)
    text = window.output.toPlainText()
    assert "somaari-terminal builtins:" in text and "`about`" in text
    assert window.input.history[-2:] == ["about", "help"]  # same path as typing them


def test_second_line_while_running_is_input_not_a_command(qtbot, window):
    # Was "refused with busy:" until 2026-10-04; now, like a terminal, a line typed while a
    # command runs is its input (sudo's password, apt's [Y/n]) and is never routed or run.
    type_command(qtbot, window, "sleep 30")
    type_command(qtbot, window, "echo later")
    qtbot.waitUntil(lambda: "echo later" in window.output.toPlainText(), timeout=3000)  # tty echo
    lines = window.output.toPlainText().splitlines()
    assert "later" not in lines and "busy:" not in "\n".join(lines)
    assert window.input.text() == ""
    assert window.input.history[-1] == "sleep 30"


def test_stop_button_kills_command(qtbot, window):
    type_command(qtbot, window, "sleep 30")
    assert window.run_state is RunState.RUNNING
    started = time.monotonic()
    qtbot.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=3000)
    assert time.monotonic() - started < 2
    assert "[stopped · exit 130 · SIGINT · " in window.output.toPlainText()


def test_ctrl_c_kills_command(qtbot, window):
    type_command(qtbot, window, "sleep 30")
    qtbot.keyClick(window.input, Qt.Key.Key_C, CTRL)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=3000)
    assert "[stopped · " in window.output.toPlainText()


def test_close_while_running_stops_command(qtbot, window):
    type_command(qtbot, window, "sleep 30")
    job = window._job
    window.close()
    assert job.is_cancelled
    assert window.pool._pool.activeThreadCount() == 0  # closeEvent waited for the command


def test_missing_shell_reported(qtbot, isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    win = MainWindow(AppConfig.model_validate({"terminal": {"shell": "/no/such/shell"}}))
    qtbot.addWidget(win)
    type_command(qtbot, win, "echo hi")
    qtbot.waitUntil(lambda: win.run_state is RunState.IDLE, timeout=3000)
    assert "shell not found: /no/such/shell" in win.output.toPlainText()


# sudo moved out of this table in Stage 5: it now needs confirmation first, see
# test_sudo_confirmed_then_handed_off below.
@pytest.mark.parametrize(("command", "hold"), [("htop", False), ("python3", False)])
def test_handoff_launches_terminal(
    qtbot, window, handoffs, fake_installed, isolated_home, command, hold
):
    type_command(qtbot, window, command)
    assert window.run_state is RunState.IDLE  # nothing ran in the PTY
    (args, kwargs) = handoffs[0]
    assert args[0] == command
    assert args[1] == isolated_home
    assert args[3] == "xfce4-terminal"
    assert kwargs["hold"] is hold
    assert "opened in xfce4-terminal (~)" in window.output.toPlainText()


def test_handoff_error_shown(qtbot, window, fake_installed, monkeypatch):
    def fail(*a, **kw):
        raise main_window_mod.ExecutorError("terminal not found: xfce4-terminal")

    monkeypatch.setattr(main_window_mod, "launch_in_terminal", fail)
    type_command(qtbot, window, "htop")
    assert window.output.toPlainText().endswith("terminal not found: xfce4-terminal")


def test_python_script_runs_in_view(qtbot, window, handoffs):
    text = run_command(qtbot, window, "python3 -c 'print(6*7)'")
    assert "\n42\n" in text
    assert handoffs == []


# --- routing (Stage 4): detector + openers; launches recorded by conftest -------------------


def last_line(win):
    return win.output.toPlainText().rstrip("\n").rsplit("\n", 1)[-1]


def chooser_lines(win):
    """The numbered options of the last chooser shown."""
    lines = win.output.toPlainText().rstrip("\n").split("\n")
    out = []
    for line in reversed(lines):
        if not line.startswith("  ") or ") " not in line:
            break
        out.append(line.strip())
    return out[::-1]


def test_url_opens_browser(qtbot, window, launches, fake_installed):
    type_command(qtbot, window, "github.com")
    assert launches[0][0] == ["/usr/bin/xdg-open", "https://github.com"]
    assert last_line(window) == "opening https://github.com"
    assert window.run_state is RunState.IDLE


def test_search_opens_engine(qtbot, window, launches, fake_installed):
    type_command(qtbot, window, "search raspberry pi 5 gpio")
    assert launches[0][0] == [
        "/usr/bin/xdg-open",
        "https://duckduckgo.com/?q=raspberry+pi+5+gpio",
    ]
    assert last_line(window) == "searching duckduckgo: raspberry pi 5 gpio"


def test_app_alias_launches(qtbot, window, launches, fake_installed):
    type_command(qtbot, window, "open vs code")
    assert launches[0][0] == ["/usr/bin/code"]
    assert last_line(window) == "launching vs code"


def test_path_opens_with_default_app(qtbot, window, launches, fake_installed, isolated_home):
    (isolated_home / "Downloads").mkdir()
    type_command(qtbot, window, "~/Downloads")
    assert launches[0][0] == ["/usr/bin/xdg-open", str(isolated_home / "Downloads")]
    assert last_line(window) == "opening ~/Downloads"


def test_missing_path_not_guessed(qtbot, window, launches):
    type_command(qtbot, window, "open ~/Documents/report.pdf")
    assert launches == []
    assert last_line(window) == "not found: ~/Documents/report.pdf"


def test_prose_without_key_is_not_run(qtbot, window, launches):
    # No TYPESAFE_API_KEY in tests: the detector declines, Jev is unavailable, nothing runs.
    type_command(qtbot, window, "find Raspberry Pi Python tutorials")
    assert launches == [] and window.run_state is RunState.IDLE
    assert last_line(window) == "AI routing unavailable — type a command, path or URL."
    assert window.ai_status is AiStatus.OFFLINE


def test_unknown_word_without_key(qtbot, window):
    type_command(qtbot, window, "nosuchcommand")
    text = window.output.toPlainText()
    assert "`nosuchcommand` isn't an installed command, file or URL" in text
    assert last_line(window) == "AI routing unavailable — type a command, path or URL."


def test_opener_error_shown(qtbot, window, launches, monkeypatch):
    real_which = shutil.which
    browsers = {"xdg-open", "brave-browser", "chromium"}
    monkeypatch.setattr(
        shutil, "which", lambda n, *a, **k: None if n in browsers else real_which(n, *a, **k)
    )
    type_command(qtbot, window, "https://github.com")
    assert launches == []
    assert last_line(window).startswith("no browser found")


def test_shell_still_runs_in_pty(qtbot, window, launches):
    text = run_command(qtbot, window, 'find . -maxdepth 0 -name "*"')
    assert "\n.\n[exit 0 · " in text
    assert launches == []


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


# --- security policy (Stage 5): every shell command goes through validate() --------------


def answer_dialog(qtbot, win, approve):
    dialog = win.confirm_dialog
    assert dialog is not None, "expected a confirmation dialog"
    qtbot.waitExposed(dialog)
    button = dialog.run_button if approve else dialog.cancel_button
    with qtbot.waitSignal(dialog.finished, timeout=2000):
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    assert win.confirm_dialog is None
    return dialog


def test_allowed_command_runs_without_dialog(qtbot, window):
    text = run_command(qtbot, window, "echo policy-ok")
    assert "\npolicy-ok\n" in text
    assert window.confirm_dialog is None


def test_blocked_command_never_runs(qtbot, window, handoffs):
    type_command(qtbot, window, "rm -rf /")
    assert "blocked: recursive delete of / (protected path)" in window.output.toPlainText()
    dialog = window.confirm_dialog
    assert dialog is not None and dialog.blocked and dialog.run_button is None
    assert window.run_state is RunState.IDLE
    answer_dialog(qtbot, window, approve=False)
    assert window.run_state is RunState.IDLE
    assert handoffs == []


def test_confirm_cancel_runs_nothing(qtbot, window, isolated_home):
    victim = isolated_home / "victim"
    victim.mkdir()
    type_command(qtbot, window, "rm -rf victim")
    assert window.run_state is RunState.IDLE  # waiting for an answer, nothing started
    answer_dialog(qtbot, window, approve=False)
    assert victim.is_dir()
    assert window.run_state is RunState.IDLE
    assert "cancelled — nothing was run" in window.output.toPlainText()
    assert window.input.text() == "rm -rf victim"  # kept for editing


def test_confirm_enter_cancels(qtbot, window, isolated_home):
    victim = isolated_home / "victim"
    victim.mkdir()
    type_command(qtbot, window, "rm -rf victim")
    dialog = window.confirm_dialog
    qtbot.waitExposed(dialog)
    with qtbot.waitSignal(dialog.finished, timeout=2000):
        qtbot.keyClick(dialog, Qt.Key.Key_Return)
    assert victim.is_dir()


def test_confirm_approve_runs(qtbot, window, isolated_home):
    victim = isolated_home / "victim"
    victim.mkdir()
    type_command(qtbot, window, "rm -rf victim")
    answer_dialog(qtbot, window, approve=True)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE and not victim.exists(), timeout=5000)
    assert not victim.exists()


@pytest.fixture
def started(window, monkeypatch):
    """Record PTY starts instead of running them (sudo must never run for real in tests)."""
    calls: list[str] = []
    monkeypatch.setattr(window, "start_command", calls.append)
    return calls


# Since 2026-10-04 sudo runs in the window (password typed into the input) instead of being
# handed off to xfce4-terminal: these replace the Stage 5 "confirmed then handed off" tests.
def test_sudo_confirmed_then_runs_in_window(qtbot, window, handoffs, started, fake_installed):
    type_command(qtbot, window, "sudo reboot")
    assert started == [] and handoffs == []  # nothing until approved
    answer_dialog(qtbot, window, approve=True)
    assert started == ["sudo reboot"]
    assert handoffs == []


def test_sudo_cancelled_runs_nothing(qtbot, window, handoffs, started, fake_installed):
    type_command(qtbot, window, "sudo apt update")
    answer_dialog(qtbot, window, approve=False)
    assert handoffs == [] and started == []


def test_nested_sudo_runs_in_window(qtbot, window, handoffs, started):
    window.run_shell("(sudo ls)")
    answer_dialog(qtbot, window, approve=True)
    assert started == ["(sudo ls)"] and handoffs == []


def test_privileged_in_handoff_restores_the_terminal(qtbot, isolated_home, handoffs, monkeypatch):
    monkeypatch.chdir(isolated_home)
    win = MainWindow(AppConfig.model_validate({"terminal": {"privileged_in_handoff": True}}))
    qtbot.addWidget(win)
    win.run_shell("sudo apt update")
    answer_dialog(qtbot, win, approve=True)
    (args, kwargs) = handoffs[0]
    assert args[0] == "sudo apt update"
    assert kwargs["hold"] is True  # keep the terminal open after the password prompt
    assert "it may ask for a password" in win.output.toPlainText()


@pytest.mark.parametrize(
    ("command", "why"),
    [
        ("sudo nano /etc/hosts", "full-screen/interactive"),
        ("sudo -u root htop", "full-screen/interactive"),
        ("sudo -i", "interactive root shell"),
        ("su", "interactive root shell"),
    ],
)
def test_privileged_full_screen_or_shell_still_hands_off(
    qtbot, window, handoffs, started, command, why
):
    window.run_shell(command)
    answer_dialog(qtbot, window, approve=True)
    assert started == []
    assert handoffs[0][0][0] == command and handoffs[0][1]["hold"] is False
    assert why in window.output.toPlainText()


# --- typing into a running command (stdin, passwords) ---------------------------------------


def test_input_goes_to_running_command(qtbot, window):
    type_command(qtbot, window, "read -r x; echo got:$x")
    assert window.input.stdin_mode
    before = window.input.history
    type_command(qtbot, window, "hello")
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=5000)
    text = window.output.toPlainText()
    assert "got:hello" in text
    assert "$ hello" not in text  # not echoed as a prompt line, not routed
    assert window.input.history == before  # not recalled later
    assert not window.input.stdin_mode


def test_password_prompt_masks_input_and_is_never_shown_or_saved(qtbot, window):
    type_command(qtbot, window, "stty -echo; printf 'pw: '; read -r p; stty echo; echo len=${#p}")
    qtbot.waitUntil(lambda: window.input.secret, timeout=5000)
    assert window.input.echoMode() is window.input.EchoMode.Password
    type_command(qtbot, window, "hunter2")
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=5000)
    text = window.output.toPlainText()
    assert "len=7" in text and "hunter2" not in text
    assert "hunter2" not in window.input.history
    assert not window.input.secret and window.input.echoMode() is window.input.EchoMode.Normal


def test_ctrl_d_ends_input_of_running_command(qtbot, window):
    type_command(qtbot, window, "cat; echo cat-done")
    type_command(qtbot, window, "line")
    qtbot.keyClick(window.input, Qt.Key.Key_D, CTRL)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=5000)
    assert window.isVisible()  # EOF went to cat, the window stays open
    assert "line\nline\ncat-done" in window.output.toPlainText()  # echo, then cat's copy


def test_no_recall_or_completion_into_running_command(qtbot, window):
    run_command(qtbot, window, "echo first")
    type_command(qtbot, window, "sleep 30")
    qtbot.keyClick(window.input, Qt.Key.Key_Up)
    assert window.input.text() == ""
    qtbot.keyClick(window.input, Qt.Key.Key_Tab)
    assert window.input.text() == ""


def test_policy_uses_session_cwd(qtbot, window, isolated_home):
    # `rm -rf *` in ~ is blocked; the same in a scratch dir only needs confirmation.
    type_command(qtbot, window, "rm -rf *")
    assert window.confirm_dialog.blocked
    answer_dialog(qtbot, window, approve=False)
    scratch = isolated_home / "scratch"
    scratch.mkdir()
    type_command(qtbot, window, "cd scratch")
    type_command(qtbot, window, "rm -rf *")
    assert not window.confirm_dialog.blocked
    answer_dialog(qtbot, window, approve=False)


# --- Jev routing (fake classifier; no network) -------------------------------------------------


@pytest.fixture
def jev(window, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    fake = FakeClassifier(decision("web_search", 0.93))
    window.jev = fake
    window.generator = fake_generator()  # a working generator (fake providers, no network)
    return fake


@pytest.fixture
def gen(window, jev):
    """The window's fake providers, by name: script their replies per test."""
    return window.generator._providers


def route(qtbot, win, text):
    type_command(qtbot, win, text)
    qtbot.waitUntil(lambda: win.run_state is RunState.IDLE, timeout=3000)
    return win.output.toPlainText()


def test_initial_ai_status(qtbot, monkeypatch):
    win = MainWindow(AppConfig())
    qtbot.addWidget(win)
    assert win.ai_status is AiStatus.OFFLINE  # no key in tests
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    win2 = MainWindow(AppConfig())
    qtbot.addWidget(win2)
    assert win2.ai_status is AiStatus.READY  # no health ping at startup
    win3 = MainWindow(AppConfig.model_validate({"router": {"ai_routing": False}}))
    qtbot.addWidget(win3)
    assert win3.ai_status is AiStatus.OFF


def test_jev_web_search_runs(qtbot, window, jev, launches, fake_installed):
    text = route(qtbot, window, "find Raspberry Pi Python tutorials")
    assert "[AI] intent: web_search · 93%\n     query: find Raspberry Pi Python tutorials" in text
    assert jev.states[0]["request"] == "find Raspberry Pi Python tutorials"
    url = launches[0][0][-1]
    assert url.startswith("https://duckduckgo.com/?q=") and "Raspberry" in url
    assert window.ai_status is AiStatus.OK


def test_jev_shell_request_goes_to_the_generator(qtbot, window, jev, gen, launches):
    jev.result = decision("shell_request", 0.95, risk=0.05)
    gen["openrouter"].replies = [proposal_json("echo proposal-ran", "Prints a word.")]
    text = route(qtbot, window, "say something")
    assert "[AI] intent: shell_request · 95%" in text
    assert (
        "[AI via openrouter · openrouter/test-model] proposed: echo proposal-ran — Prints a word."
        in text
    )
    assert "\nproposal-ran\n" in text  # read-only (echo): ran without a dialog
    assert window.confirm_dialog is None and launches == []
    assert json.loads(gen["openrouter"].calls[0]["user"])["request"] == "say something"


def test_jev_help(qtbot, window, jev):
    jev.result = decision("help", 0.9)
    text = route(qtbot, window, "what can you do?")
    assert "somaari-terminal builtins:" in text


def test_jev_medium_confidence_shows_chooser(qtbot, window, jev, launches):
    jev.result = decision("web_search", 0.6, p=0.6)
    text = route(qtbot, window, "raspberry pi cases")
    assert "I couldn't confidently" not in text
    assert "[AI] intent: web_search · 60% · not sure" in text
    assert "Did you mean — click one or press its number:" in text
    options = chooser_lines(window)
    assert options[0] == "1) Web search (60%)" and options[-1].endswith(") Cancel")
    assert launches == []


def test_jev_low_confidence_says_so(qtbot, window, jev, launches):
    jev.result = decision("ask_ai", 0.2, p=0.4)
    text = route(qtbot, window, "pi thing")
    assert "I couldn't confidently work out what you want." in text
    assert chooser_lines(window)[0] == "1) Ask AI (40%)"
    assert launches == []


def test_jev_offline_keeps_terminal_usable(qtbot, window, jev):
    jev.result = JevOffline("cannot reach TypeSafe")
    route(qtbot, window, "show me the files here")
    assert last_line(window) == "AI routing unavailable — type a command, path or URL."
    assert window.ai_status is AiStatus.OFFLINE
    assert "hello-offline" in run_command(qtbot, window, "echo hello-offline")


def test_jev_bad_response(qtbot, window, jev):
    jev.result = JevBadResponse("junk")
    route(qtbot, window, "show me the files here")
    assert last_line(window) == "Router error: invalid decision received."
    assert window.ai_status is AiStatus.ERROR


def test_jev_lookup_is_busy_and_stop_abandons_it(qtbot, window, jev):
    release = threading.Event()

    class Slow(FakeClassifier):
        def classify(self, state):
            release.wait(5)
            return super().classify(state)

    window.jev = Slow(decision("web_search", 0.93))
    type_command(qtbot, window, "find Raspberry Pi Python tutorials")
    assert window.run_state is RunState.ROUTING
    assert window.stop_button.isEnabled()
    type_command(qtbot, window, "echo too-soon")
    assert "busy:" in last_line(window)
    window.stop_requested.emit()
    assert window.run_state is RunState.IDLE
    assert last_line(window) == "cancelled — AI lookup abandoned"
    release.set()
    qtbot.wait(200)  # let the abandoned lookup finish; its answer must be dropped
    assert "[AI]" not in window.output.toPlainText()
    assert "later-ok" in run_command(qtbot, window, "echo later-ok")


def test_gui_thread_not_blocked_by_jev(qtbot, window, jev):
    release = threading.Event()

    class Slow(FakeClassifier):
        def classify(self, state):
            release.wait(5)
            return super().classify(state)

    window.jev = Slow(decision("web_search", 0.3))
    ticks = []
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    type_command(qtbot, window, "something vague")
    qtbot.wait(200)
    assert len(ticks) >= 5
    release.set()
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=3000)
    timer.stop()


# --- target resolution and the chooser (Stage 7) -----------------------------------------------


@pytest.fixture
def files(isolated_home):
    (isolated_home / "README.md").write_text("hi")
    (isolated_home / "notes.txt").write_text("x")
    return isolated_home


def link_lines(win):
    doc = win.output.document()
    block, found = doc.begin(), []
    while block.isValid():
        if block.text().startswith("  ") and block.text().strip()[:2] in ("1)", "2)", "3)"):
            found.append(block)
        block = block.next()
    return found


def click_block(qtbot, win, block):
    from PySide6.QtGui import QTextCursor

    cursor = QTextCursor(block)
    cursor.setPosition(block.position() + 4)
    point = win.output.cursorRect(cursor).center()
    qtbot.mouseClick(win.output.viewport(), Qt.MouseButton.LeftButton, pos=point)


def test_open_the_readme(qtbot, window, jev, files, launches, fake_installed):
    # Candidates sort case-insensitively: notes.txt = c01, README.md = c02.
    jev.result = decision("open_file", 0.95)
    jev.target = target("c02")
    text = route(qtbot, window, "open the README")
    assert launches == [(["/usr/bin/xdg-open", str(files / "README.md")], files)]
    assert "[AI] intent: open_file · 95%\n     target: README.md — ~ · just now · 97%" in text
    assert "README.md" not in json.dumps(jev.states)  # the intent request never lists files


def test_chooser_click_opens_that_candidate(qtbot, window, jev, files, launches, fake_installed):
    jev.result = decision("open_file", 0.95)
    jev.target = target("none", 0.9, exists=0.1)
    text = route(qtbot, window, "open the banana file")
    assert "I couldn't tell which one you mean — click one or press its number:" in text
    lines = link_lines(window)
    assert len(lines) == 2 and launches == []
    click_block(qtbot, window, lines[0])
    opened = launches[-1][0][-1]
    assert opened in (str(files / "README.md"), str(files / "notes.txt"))
    assert lines[0].text().strip().split(") ", 1)[1].startswith(Path(opened).name)


def test_forged_or_stale_links_open_nothing(qtbot, window, jev, files, launches, fake_installed):
    jev.result = decision("open_file", 0.95)
    jev.target = target("none", 0.9, exists=0.1)
    route(qtbot, window, "open the banana file")
    serial = window._chooser_serial
    for href in (
        f"choose:{serial}:c99",  # id never offered
        f"choose:{serial}:{files / 'README.md'}",  # a real path instead of an id
        f"choose:{serial + 1}:c01",  # wrong chooser
        "file:///etc/passwd",
        f"open:{serial}:c01",
    ):
        window.output.link_activated.emit(href)
        assert launches == []
        assert last_line(window).startswith("that choice has expired")
    # A new request makes the old chooser stale.
    run_command(qtbot, window, "echo next")
    window.output.link_activated.emit(f"choose:{serial}:c01")
    assert launches == []


def test_file_created_after_gathering_is_never_offered(
    qtbot, window, jev, files, launches, fake_installed
):
    jev.result = decision("open_file", 0.95)
    jev.target = target("none", 0.9, exists=0.1)
    route(qtbot, window, "open the banana file")
    (files / "banana.txt").write_text("late")
    offered = jev.target_states[0]["candidates"]
    assert all("banana" not in label for label in offered.values())
    for cid in ("c03", "c04"):
        window.output.link_activated.emit(f"choose:{window._chooser_serial}:{cid}")
    assert launches == []


def test_unknown_target_id_opens_nothing(qtbot, window, jev, files, launches, fake_installed):
    jev.result = decision("open_file", 0.95)
    jev.target = target("c42")  # Jev "answers" an id that was never offered
    route(qtbot, window, "open the README")
    assert launches == []
    assert last_line(window) == "Router error: invalid decision received."


def test_nothing_to_choose_from(qtbot, window, jev, isolated_home, launches):
    jev.result = decision("open_file", 0.95)
    route(qtbot, window, "open the README")  # empty home: no candidates, no second request
    assert last_line(window).startswith("Nothing here matches")
    assert jev.target_states == [] and launches == []


# --- generator (Stage 8; fake providers, no network) --------------------------------------------


def shell_request(qtbot, window, jev, gen, command, risk=0.05, text="do the thing"):
    jev.result = decision("shell_request", 0.95, risk=risk)
    gen["openrouter"].replies = [proposal_json(command, "Does the thing.")]
    return route(qtbot, window, text)


def test_ai_proposal_rm_rf_home_is_blocked(qtbot, window, jev, gen, handoffs, isolated_home):
    started = []
    window.start_command = lambda command: started.append(command)
    text = shell_request(qtbot, window, jev, gen, "rm -rf ~", text="clean my home folder")
    assert "proposed: rm -rf ~" in text
    assert "blocked: recursive delete of ~" in text
    dialog = window.confirm_dialog
    assert dialog is not None and dialog.blocked and dialog.run_button is None
    answer_dialog(qtbot, window, approve=False)
    assert started == [] and handoffs == []
    assert isolated_home.is_dir()


def test_ai_proposal_that_changes_things_needs_confirmation(qtbot, window, jev, gen, isolated_home):
    victim = isolated_home / "victim"
    victim.mkdir()
    shell_request(qtbot, window, jev, gen, "rm -r victim")
    dialog = window.confirm_dialog
    assert dialog is not None and not dialog.blocked
    answer_dialog(qtbot, window, approve=False)
    assert victim.is_dir()
    assert window.input.text() == "rm -r victim"  # Cancel keeps it for editing


def test_risk_hint_raises_allow_to_confirm(qtbot, window, jev, gen):
    started = []
    window.start_command = lambda command: started.append(command)
    shell_request(qtbot, window, jev, gen, "ls", risk=0.9, text="delete all temporary files")
    assert window.confirm_dialog is not None and not window.confirm_dialog.blocked
    answer_dialog(qtbot, window, approve=False)
    assert started == []


def test_same_command_without_risk_runs(qtbot, window, jev, gen):
    started = []
    window.start_command = lambda command: started.append(command)
    shell_request(qtbot, window, jev, gen, "ls", risk=0.1)
    assert started == ["ls"] and window.confirm_dialog is None


def test_cannot_runs_nothing(qtbot, window, jev, gen, handoffs):
    started = []
    window.start_command = lambda command: started.append(command)
    jev.result = decision("shell_request", 0.95)
    gen["openrouter"].replies = [proposal_json("", "cannot: which file do you mean?")]
    text = route(qtbot, window, "fix it")
    assert (
        last_line(window)
        == "[AI via openrouter · openrouter/test-model] cannot: which file do you mean?"
    )
    assert started == [] and handoffs == [] and window.confirm_dialog is None
    assert gen["anthropic"].calls == []
    assert "edit instead" not in text


def test_invalid_proposals_run_nothing(qtbot, window, jev, gen, handoffs):
    started = []
    window.start_command = lambda command: started.append(command)
    jev.result = decision("shell_request", 0.95)
    gen["openrouter"].replies = ["not json"]
    gen["anthropic"].replies = ['{"command": "ls"}']
    route(qtbot, window, "list stuff")
    assert last_line(window) == "Router error: invalid proposal received."
    assert started == [] and handoffs == [] and window.confirm_dialog is None


def test_fallback_is_shown(qtbot, window, jev, gen):
    window.start_command = lambda command: None
    jev.result = decision("shell_request", 0.95)
    gen["openrouter"].replies = [err("rate_limit")]
    text = route(qtbot, window, "show disk usage")
    assert "[AI via anthropic · anthropic/test-model] proposed: ls -la" in text


def test_alt_e_and_edit_link_put_the_proposal_in_the_input(qtbot, window, jev, gen):
    window.start_command = lambda command: None
    shell_request(qtbot, window, jev, gen, "df -h")
    assert "edit instead (Alt+E)" in window.output.toPlainText()
    qtbot.keyClick(window.input, Qt.Key.Key_E, Qt.KeyboardModifier.AltModifier)
    assert window.input.text() == "df -h"
    window.input.clear()
    window._on_link(f"edit:{window._proposal_serial}")
    assert window.input.text() == "df -h"
    window.input.clear()
    window._on_link("edit:999")
    assert window.input.text() == "" and last_line(window) == "that proposal has expired"


def test_no_generator_shows_chooser(qtbot, window, jev, launches, fake_installed):
    window.generator = fake_generator(
        openrouter=FakeProvider("openrouter", ok=False),
        anthropic=FakeProvider("anthropic", ok=False),
    )
    jev.result = decision("shell_request", 0.95)
    text = route(qtbot, window, "what is using my RAM?")
    assert "No AI generator available." in text
    assert "1) search the web for it" in text and "2) type the command myself" in text
    serial = window._chooser_serial
    window._on_link(f"act:{serial}:type")
    assert window.input.text() == "what is using my RAM?"
    window._on_link(f"act:{serial}:search")  # used up: expired
    assert launches == [] and "expired" in last_line(window)

    route(qtbot, window, "what is using my RAM?")
    window._on_link(f"act:{window._chooser_serial}:search")
    assert launches and "duckduckgo.com" in launches[0][0][-1]

    route(qtbot, window, "what is using my RAM?")
    window._on_link(f"act:{window._chooser_serial}:cancel")
    assert last_line(window) == "cancelled — nothing was run"
    assert len(launches) == 1


def test_no_generator_chooser_hides_ai_options(qtbot, window, jev):
    window.generator = fake_generator(
        openrouter=FakeProvider("openrouter", ok=False),
        anthropic=FakeProvider("anthropic", ok=False),
    )
    jev.result = decision("shell_request", 0.6, p=0.6)
    route(qtbot, window, "hmm memory")
    options = " ".join(chooser_lines(window))
    assert "Web search" in options
    assert "Have AI write" not in options and "Ask AI" not in options


def test_ask_ai_streams_and_never_executes(qtbot, window, jev, gen, handoffs, launches):
    started = []
    window.start_command = lambda command: started.append(command)
    jev.result = decision("ask_ai", 0.95)
    gen["openrouter"].chunks = ["A symlink ", "points at another file."]
    text = route(qtbot, window, "explain what a symlink is")
    assert "[AI via openrouter · openrouter/test-model]\nA symlink points at another file." in text
    assert started == [] and handoffs == [] and launches == [] and window.confirm_dialog is None
    assert gen["openrouter"].stream_calls[0]["user"] == "explain what a symlink is"


def test_ask_ai_error_mid_answer(qtbot, window, jev, gen):
    jev.result = decision("ask_ai", 0.95)
    gen["openrouter"].chunks = ["partial", err("server")]
    route(qtbot, window, "explain it all")
    assert last_line(window) == "answer cut short (server)"
    assert gen["anthropic"].stream_calls == []


def test_summarise_that_sends_the_last_output_tail(qtbot, window, jev, gen):
    run_command(qtbot, window, "echo summary-source-line")
    jev.result = decision("ask_ai", 0.95)
    route(qtbot, window, "summarise that")
    sent = gen["openrouter"].stream_calls[0]["user"]
    assert sent.startswith("summarise that\n\nOutput of my last command")
    assert "summary-source-line" in sent
    route(qtbot, window, "write a haiku about the sea")
    # Stage 9: recent-turn summaries go along, but the output tail only when referred to.
    haiku = gen["openrouter"].stream_calls[1]["user"]
    assert haiku.startswith("write a haiku about the sea\n\nEarlier in this session")
    assert "<output>" not in haiku


def test_stop_abandons_generation(qtbot, window, jev, gen):
    started = []
    window.start_command = lambda command: started.append(command)
    release = threading.Event()
    gen["openrouter"].release = release
    jev.result = decision("shell_request", 0.95)
    type_command(qtbot, window, "list files")
    qtbot.waitUntil(lambda: window.run_state is RunState.THINKING, timeout=3000)
    assert window.stop_button.isEnabled()
    window.stop_requested.emit()
    assert window.run_state is RunState.IDLE
    assert last_line(window) == "cancelled — AI lookup abandoned"
    release.set()
    qtbot.wait(200)
    assert "proposed:" not in window.output.toPlainText()
    assert started == []


def test_stop_during_answer(qtbot, window, jev, gen):
    release = threading.Event()
    gen["openrouter"].release = release
    gen["openrouter"].chunks = ["one ", "two ", "three"]
    jev.result = decision("ask_ai", 0.95)
    type_command(qtbot, window, "tell me a story")
    qtbot.waitUntil(lambda: window.run_state is RunState.THINKING, timeout=3000)
    window.stop_requested.emit()
    release.set()
    qtbot.wait(200)
    assert window.run_state is RunState.IDLE
    assert "three" not in window.output.toPlainText()


def test_gui_thread_not_blocked_by_generator(qtbot, window, jev, gen):
    window.start_command = lambda command: None
    release = threading.Event()
    gen["openrouter"].release = release
    jev.result = decision("shell_request", 0.95)
    ticks = []
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    type_command(qtbot, window, "list files")
    qtbot.wait(200)
    assert len(ticks) >= 5
    release.set()
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=3000)
    timer.stop()


# --- Stage 9: history and conversation context --------------------------------------------------

SECRET = "sk-or-v1-" + "Qw3" * 12


def history_dir(home: Path) -> Path:
    return home / ".local" / "share" / "somaari-terminal" / "history"


def test_three_turn_conversation(qtbot, window, jev, gen, launches, isolated_home, fake_installed):
    project = isolated_home / "projects" / "x"
    project.mkdir(parents=True)
    for name in ("main.py", "utils.py", "README.md"):
        (project / name).write_text("")

    type_command(qtbot, window, "cd ~/projects/x")
    assert window.cwd == project

    jev.result = decision("shell_request", 0.95)
    gen["openrouter"].replies = [proposal_json("ls *.py", "Lists the Python files.")]
    text = route(qtbot, window, "show the python files")
    assert "main.py" in text and "utils.py" in text
    sent = json.loads(gen["openrouter"].calls[0]["user"])
    assert sent["current_folder"] == "x"
    assert sent["recent_turns"] == [
        {"request": "cd ~/projects/x", "handled_as": "builtin", "folder": "home"}
    ]

    offered = {}

    def pick_listed_main(ids):
        labels = jev.target_states[-1]["candidates"]
        offered.update(labels)
        return target(next(i for i in ids if labels[i].startswith("main.py")))

    jev.result = decision("open_file", 0.95)
    jev.target = pick_listed_main
    route(qtbot, window, "open the main one")
    state = jev.states[-1]
    assert [t["request"] for t in state["recent_turns"]] == [
        "cd ~/projects/x",
        "show the python files",
    ]
    listed_turn = state["recent_turns"][1]
    assert listed_turn["command"] == "ls *.py" and listed_turn["exit_code"] == 0
    assert listed_turn["listed_files"] == ["main.py", "utils.py"]
    assert "listed by the previous request" in offered["c01"]
    assert launches[-1][0][-1] == str(project / "main.py")


def test_turns_saved_redacted_on_close(qtbot, window, isolated_home):
    run_command(qtbot, window, "echo hello")
    type_command(qtbot, window, f"export OPENROUTER_API_KEY={SECRET}")
    window.close()
    path = history_dir(isolated_home) / "turns.jsonl"
    qtbot.waitUntil(path.exists, timeout=3000)
    turns = [json.loads(x) for x in path.read_text().splitlines()]
    assert [t["input"] for t in turns] == ["echo hello", "export OPENROUTER_API_KEY=[REDACTED]"]
    assert turns[0]["result"]["exit_code"] == 0 and turns[0]["result"]["head"] == ["hello"]
    assert SECRET not in path.read_text()


HOOK = (
    "https://api.cloudflare.com/client/v4/pages/webhooks/deploy_hooks/"
    "ae2e4265-67e8-4532-a462-e5567530fa0c"
)


def bash_window(qtbot, home: Path, **history) -> MainWindow:
    """A window whose shell history is ~/.bash_history (whatever the test machine's shell)."""
    cfg = {"shell_history_file": str(home / ".bash_history"), **history}
    win = MainWindow(AppConfig.model_validate({"history": cfg}))
    qtbot.addWidget(win)
    return win


def test_recall_and_panel_come_from_the_shell_history_file(qtbot, isolated_home):
    (isolated_home / ".bash_history").write_text("ls -la\ngit status\n")
    win = bash_window(qtbot, isolated_home)
    qtbot.waitUntil(lambda: win.input.history == ["ls -la", "git status"], timeout=3000)
    assert win.panel.history_commands() == ["git status", "ls -la"]
    qtbot.keyClick(win.input, Qt.Key.Key_Up)
    assert win.input.text() == "git status"


def test_commands_run_are_appended_redacted(qtbot, isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    path = isolated_home / ".bash_history"
    win = bash_window(qtbot, isolated_home)
    run_command(qtbot, win, "echo one")
    type_command(qtbot, win, f"export OPENROUTER_API_KEY={SECRET}")
    type_command(qtbot, win, " echo hidden")  # leading space: never saved
    qtbot.waitUntil(lambda: win.run_state is RunState.IDLE, timeout=3000)
    run_command(qtbot, win, "echo two")
    qtbot.waitUntil(lambda: path.exists() and path.read_text().count("\n") == 3, timeout=3000)
    assert path.read_text() == "echo one\nexport OPENROUTER_API_KEY=[REDACTED]\necho two\n"
    assert win.panel.history_commands() == [
        "echo two",
        "export OPENROUTER_API_KEY=[REDACTED]",
        "echo one",
    ]
    win.close()
    again = bash_window(qtbot, isolated_home)
    qtbot.waitUntil(lambda: len(again.input.history) == 3, timeout=3000)
    qtbot.keyClick(again.input, Qt.Key.Key_Up)
    assert again.input.text() == "echo two"


def test_line_removed_from_the_file_leaves_the_panel(qtbot, isolated_home):
    path = isolated_home / ".bash_history"
    path.write_text(f"ls\ngh secret set {HOOK}\npwd\n")
    win = bash_window(qtbot, isolated_home)
    qtbot.waitUntil(lambda: len(win.panel.history_commands()) == 3, timeout=3000)
    path.write_text("ls\npwd\n")  # edited by hand (or rewritten by another shell)
    qtbot.waitUntil(lambda: win.panel.history_commands() == ["pwd", "ls"], timeout=3000)
    assert win.input.history == ["ls", "pwd"]


def test_requests_stay_in_recall_but_not_in_the_file(qtbot, isolated_home, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    path = isolated_home / ".bash_history"
    path.write_text("ls\n")
    win = bash_window(qtbot, isolated_home)
    qtbot.waitUntil(lambda: win.input.history == ["ls"], timeout=3000)
    route(qtbot, win, "show me the biggest files here")  # not a command: never written
    win.reload_shell_history()
    qtbot.wait(200)
    assert path.read_text() == "ls\n"
    assert win.panel.history_commands() == ["ls"]
    assert win.input.history == ["ls", "show me the biggest files here"]


def test_history_saving_can_be_off(qtbot, isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    win = bash_window(qtbot, isolated_home, save_commands=False)
    type_command(qtbot, win, "pwd")
    type_command(qtbot, win, "help")
    win.reload_shell_history()  # a re-read keeps the commands run this session
    qtbot.wait(200)
    win.close()
    assert not (isolated_home / ".bash_history").exists()
    assert win.input.history == ["pwd", "help"]  # recall still works in the session
    assert win.panel.history_commands() == ["pwd"]  # `help` is somaari-terminal's, not the shell's


def test_text_with_a_secret_never_goes_to_ai(qtbot, window, jev, gen):
    out = route(qtbot, window, f"! gh secret set {HOOK} -R me/repo")
    assert jev.states == []
    assert all(p.calls == [] and p.stream_calls == [] for p in gen.values())
    assert "not sent to AI" in out
    assert "run it as a shell command, exactly as typed" in out
    assert window.turns.current.route == "secret"


def test_secret_guard_runs_as_typed_on_request(qtbot, window, jev, monkeypatch):
    started = []
    monkeypatch.setattr(window, "start_command", started.append)
    route(qtbot, window, f"please post to {HOOK}")
    window.choose_number(1)
    assert started == [f"please post to {HOOK}"]
    assert jev.states == []


def test_blocked_ai_command_is_noted_not_run(qtbot, window, jev, gen):
    shell_request(qtbot, window, jev, gen, "rm -rf ~", text="clean my home folder")
    turn = window.turns.current
    assert turn.command == "rm -rf ~" and turn.result.note == "blocked"
    assert turn.route == "shell_request" and turn.source == "jev"


# --- Stage 10: chooser, status bar, settings, timestamps, completion ------------------------------


def low_confidence(qtbot, window, jev, text, intent="web_search", p=0.6):
    jev.result = decision(intent, 0.6, p=p)
    route(qtbot, window, text)
    return chooser_lines(window)


def press(qtbot, window, n):
    qtbot.keyClick(window.input, getattr(Qt.Key, f"Key_{n}"))


def option_number(lines, prefix):
    return next(
        int(line.split(")")[0]) for line in lines if line.split(") ", 1)[1].startswith(prefix)
    )


def test_low_confidence_number_key_runs_web_search(qtbot, window, jev, launches, fake_installed):
    lines = low_confidence(qtbot, window, jev, "raspberry pi cases")
    assert window.input.choice_count == len(lines)
    press(qtbot, window, 1)  # 1) Web search (60%)
    assert launches and "duckduckgo.com/?q=raspberry+pi+cases" in launches[0][0][-1]
    assert window.input.text() == "" and window.input.choice_count == 0
    press(qtbot, window, 1)  # used up: now just a typed digit
    assert window.input.text() == "1" and len(launches) == 1


def test_number_keys_type_when_the_input_has_text(qtbot, window, jev, launches, fake_installed):
    low_confidence(qtbot, window, jev, "raspberry pi cases")
    qtbot.keyClicks(window.input, "x")
    press(qtbot, window, 1)
    assert window.input.text() == "x1" and launches == []


def test_run_as_shell_is_the_typed_text_under_user_policy(qtbot, window, jev, handoffs):
    started = []
    window.start_command = lambda command: started.append(command)
    lines = low_confidence(qtbot, window, jev, "pi thing")
    press(qtbot, window, option_number(lines, "Run as shell"))
    assert started == ["pi thing"]
    assert window.turns.current.route == "shell"


def test_run_as_shell_still_checks_policy(qtbot, window, jev, handoffs):
    started = []
    window.start_command = lambda command: started.append(command)
    lines = low_confidence(qtbot, window, jev, "shutdown now please")
    press(qtbot, window, option_number(lines, "Run as shell"))
    assert window.confirm_dialog is not None  # user-origin shutdown asks first
    answer_dialog(qtbot, window, approve=False)
    assert started == [] and handoffs == []


def test_chooser_generate_and_ask(qtbot, window, jev, gen):
    started = []
    window.start_command = lambda command: started.append(command)
    gen["openrouter"].replies = [proposal_json("uptime", "Shows uptime.")]
    lines = low_confidence(qtbot, window, jev, "how long up", intent="shell_request")
    assert lines[0] == "1) Have AI write the command (60%)"
    press(qtbot, window, 1)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=3000)
    assert "proposed: uptime" in window.output.toPlainText() and started == ["uptime"]

    lines = low_confidence(qtbot, window, jev, "what is a symlink", intent="ask_ai")
    press(qtbot, window, option_number(lines, "Ask AI"))
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=3000)
    assert window.output.toPlainText().endswith("Hello there.")


def test_chooser_open_url_and_launch_app(qtbot, window, jev, launches, fake_installed):
    lines = low_confidence(qtbot, window, jev, "that github.com page")
    press(qtbot, window, option_number(lines, "Open URL https://github.com"))
    assert launches[-1][0][-1] == "https://github.com"
    lines = low_confidence(qtbot, window, jev, "maybe code?")
    press(qtbot, window, option_number(lines, "Launch code"))
    assert launches[-1][0] == ["/usr/bin/code"]


def test_chooser_open_file_uses_a_file_dialog(
    qtbot, window, jev, launches, fake_installed, isolated_home
):
    (isolated_home / "report.pdf").write_text("x")
    lines = low_confidence(qtbot, window, jev, "the report thing")
    press(qtbot, window, option_number(lines, "Open file…"))
    dialog = window.file_dialog
    assert dialog is not None and dialog.isVisible()
    assert Path(dialog.directory().absolutePath()) == isolated_home
    assert launches == []
    dialog.fileSelected.emit(str(isolated_home / "report.pdf"))
    dialog.reject()
    assert launches[-1][0] == ["/usr/bin/xdg-open", str(isolated_home / "report.pdf")]


def test_chooser_cancel_and_stale_numbers(qtbot, window, jev, launches):
    lines = low_confidence(qtbot, window, jev, "pi thing")
    press(qtbot, window, len(lines))  # Cancel is last
    assert last_line(window) == "cancelled — nothing was run" and launches == []
    serial = window._chooser_serial
    window._on_link(f"act:{serial}:search")
    assert "expired" in last_line(window) and launches == []


def test_target_chooser_number_key(qtbot, window, jev, files, launches, fake_installed):
    jev.result = decision("open_file", 0.95)
    jev.target = target("none", 0.9, exists=0.1)
    route(qtbot, window, "open the banana file")
    press(qtbot, window, 2)
    assert launches[-1][0] == ["/usr/bin/xdg-open", str(files / "README.md")]
    window._on_link(f"choose:{window._chooser_serial}:c01")  # used: expired
    assert len(launches) == 1


def test_compact_decisions(qtbot, isolated_home, monkeypatch, launches, fake_installed):
    monkeypatch.chdir(isolated_home)
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    win = MainWindow(AppConfig.model_validate({"ui": {"show_decisions": False}}))
    qtbot.addWidget(win)
    win.jev = FakeClassifier(decision("web_search", 0.93))
    text = route(qtbot, win, "find Raspberry Pi Python tutorials")
    assert "[AI] web search 93% → find Raspberry Pi Python tutorials" in text
    assert "     query:" not in text


def test_timestamps(qtbot, isolated_home, monkeypatch):
    import re

    monkeypatch.chdir(isolated_home)
    win = MainWindow(AppConfig.model_validate({"ui": {"timestamps": True}}))
    qtbot.addWidget(win)
    run_command(qtbot, win, "pwd")
    assert re.search(r"^\[\d\d:\d\d:\d\d\] .+ \$ pwd$", win.output.toPlainText(), re.M)


def test_no_timestamps_by_default(qtbot, window):
    run_command(qtbot, window, "pwd")
    assert f"\n{window.prompt_label.text()} pwd\n" in window.output.toPlainText()


def color_of_line(win, text):
    block = win.output.document().begin()
    while block.isValid():
        if block.text() == text:
            return block.begin().fragment().charFormat().foreground().color().name()
        block = block.next()
    raise AssertionError(f"no line {text!r}")


def test_error_messages_and_colours(qtbot, window, jev):
    from somaari_terminal.gui.terminal_view import THEMES

    theme = THEMES["dark"]
    jev.result = JevOffline("down")
    route(qtbot, window, "show me the files here")
    msg = "AI routing unavailable — type a command, path or URL."
    assert color_of_line(window, msg) == theme[OutputKind.WARNING]
    jev.result = JevBadResponse("junk")
    route(qtbot, window, "show me the files here")
    assert (
        color_of_line(window, "Router error: invalid decision received.")
        == theme[OutputKind.STDERR]
    )


def test_bad_proposal_red_and_no_generator_amber_with_chooser(qtbot, window, jev, gen):
    from somaari_terminal.gui.terminal_view import THEMES

    theme = THEMES["dark"]
    jev.result = decision("shell_request", 0.95)
    gen["openrouter"].replies = ["junk"]
    gen["anthropic"].replies = ["junk"]
    route(qtbot, window, "list stuff")
    assert (
        color_of_line(window, "Router error: invalid proposal received.")
        == theme[OutputKind.STDERR]
    )
    assert window.generator_status == "failed"

    # Providers vanish between the Jev check and the call: message + the same chooser.
    gen["openrouter"].ok = gen["anthropic"].ok = False
    window.generate_command("list stuff", None)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=3000)
    assert color_of_line(window, "No AI generator available.") == theme[OutputKind.WARNING]
    assert chooser_lines(window)[0] == "1) search the web for it"
    assert window.generator_status == "none available"


def test_ollama_not_running_message(qtbot, window, jev):
    cfg = AppConfig.model_validate(
        {"ollama": {"enabled": True}, "generator": {"providers": ["ollama"]}}
    )
    window._config = cfg
    down = "Ollama not running (http://localhost:11434)."
    window.generator = fake_generator(cfg, ollama=FakeProvider("ollama", ok=False, reason=down))
    window.generate_command("list files", None)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=3000)
    assert last_line(window) == down
    assert window.ollama_label.text() == "Ollama not running"


# --- status bar ----------------------------------------------------------------------------


def test_status_bar_at_start(window, isolated_home):
    assert window.gen_label.text() == "Generator: none available"  # no keys in tests
    assert window.ollama_label.text() == "Ollama: off"
    assert window.cwd_label.text() == "~"
    assert not window._status_timer.isActive()  # Ollama off: nothing ever checks it


def test_status_bar_with_a_cloud_key(qtbot, monkeypatch):
    from generator_fakes import OPENROUTER_KEY

    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_KEY)
    win = MainWindow(AppConfig())
    qtbot.addWidget(win)
    assert win.gen_label.text() == "Generator: ready"
    win2 = MainWindow(AppConfig.model_validate({"privacy": {"allow_cloud": False}}))
    qtbot.addWidget(win2)
    assert win2.gen_label.text() == "Generator: none available"


def test_status_shows_who_answered(qtbot, window, jev, gen):
    window.start_command = lambda command: None
    jev.result = decision("shell_request", 0.95)
    gen["openrouter"].replies = [err("rate_limit")]
    route(qtbot, window, "show disk usage")
    assert window.gen_label.text() == "Generator: anthropic · anthropic/test-model"
    jev.result = decision("ask_ai", 0.95)
    route(qtbot, window, "what is a symlink")
    assert window.gen_label.text() == "Generator: openrouter · openrouter/test-model"


def test_status_cwd_follows_cd(qtbot, window, isolated_home):
    (isolated_home / "sub").mkdir()
    type_command(qtbot, window, "cd sub")
    assert window.cwd_label.text() == "~/sub"


def test_ollama_status_checked_only_when_enabled_and_shown(qtbot, isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    cfg = AppConfig.model_validate({"ollama": {"enabled": True}})
    win = MainWindow(cfg)
    qtbot.addWidget(win)
    down = "Ollama not running (http://localhost:11434)."
    probe = FakeProvider("ollama", ok=False, reason=down)
    win.generator = fake_generator(cfg, ollama=probe)
    assert win.ollama_label.text() == "Ollama: …"
    assert win.gen_label.text() == "Generator: checking…"
    assert not win._status_timer.isActive()  # hidden: no timer
    win.show()
    assert win._status_timer.isActive()
    assert win._status_timer.interval() >= 60_000  # at most once a minute
    qtbot.waitUntil(lambda: win.ollama_label.text() == "Ollama not running", timeout=3000)
    assert win.gen_label.text() == "Generator: none available"
    # The probe's `done` (clears _ollama_checking) can land just after `finished`; a tick before
    # then is skipped by design, so wait for it rather than racing it.
    qtbot.waitUntil(lambda: not win._ollama_checking, timeout=3000)
    probe.ok = True
    win._status_timer.timeout.emit()
    qtbot.waitUntil(lambda: win.ollama_label.text() == "Ollama: ok", timeout=3000)
    assert win.gen_label.text() == "Generator: ready"
    win.hide()
    assert not win._status_timer.isActive()


def test_ollama_off_is_never_contacted(qtbot, window):
    calls = []
    window.generator.ollama_status = lambda: calls.append(1)
    window.check_ollama()
    window._status_timer.timeout.emit()
    qtbot.wait(50)
    assert calls == [] and window.ollama_label.text() == "Ollama: off"


# --- settings applied live ------------------------------------------------------------------


def test_settings_saved_apply_now(qtbot, window):
    window.open_settings()
    dialog = window.settings_dialog
    dialog.timestamps.setChecked(True)
    dialog.save()
    assert window._config.ui.timestamps
    assert "settings saved to ~/.config/somaari-terminal/config.yaml" in window.output.toPlainText()
    run_command(qtbot, window, "pwd")
    assert "] " + window.prompt_label.text() + " pwd" in window.output.toPlainText()
    # Reopening shows the saved state.
    window.open_settings()
    assert window.settings_dialog.timestamps.isChecked()
    window.settings_dialog.reject()


def test_settings_rebuild_ai_clients(qtbot, window):
    old_jev, old_gen = window.jev, window.generator
    window.apply_config(AppConfig.model_validate({"privacy": {"output_chars": 0}}))
    assert window.jev is not old_jev and window.generator is not old_gen
    assert window._output_tail.limit == 0
    assert old_jev in window._retired and old_gen in window._retired


# --- tab completion ---------------------------------------------------------------------------


def test_tab_completes_a_path(qtbot, window, isolated_home):
    (isolated_home / "zebra-notes.txt").write_text("x")
    qtbot.keyClicks(window.input, "cat zeb")
    qtbot.keyClick(window.input, Qt.Key.Key_Tab)
    qtbot.waitUntil(lambda: window.input.text() == "cat zebra-notes.txt ", timeout=3000)
    assert window.input.cursorPosition() == len("cat zebra-notes.txt ")


def test_tab_lists_ambiguous_matches(qtbot, window, isolated_home):
    (isolated_home / "zeta1").write_text("x")
    (isolated_home / "zeta2").mkdir()
    qtbot.keyClicks(window.input, "cat zeta")
    qtbot.keyClick(window.input, Qt.Key.Key_Tab)
    qtbot.waitUntil(lambda: last_line(window) == "zeta1  zeta2/", timeout=3000)
    assert window.input.text() == "cat zeta"


def test_tab_result_dropped_if_input_changed(qtbot, window, isolated_home):
    (isolated_home / "zebra-notes.txt").write_text("x")
    window.input.setText("cat zeb")
    window._on_completion(
        __import__("somaari_terminal.completion", fromlist=["Completion"]).Completion(
            "cat zebra ", 10
        ),
        "cat ze",
        6,
    )
    assert window.input.text() == "cat zeb"


# --- Stage 12: bounded recall, --profile timings ---------------------------------------------


def test_recall_is_capped_in_memory(qtbot):
    from somaari_terminal.gui.terminal_view import CommandInput

    box = CommandInput()
    qtbot.addWidget(box)
    box.max_history = 3
    box.set_history(["a", "b", "c", "d", "e"])
    assert box.history == ["c", "d", "e"]
    for cmd in ("f", "g"):
        box.add_history(cmd)
    assert box.history == ["e", "f", "g"]
    box.max_history = 0  # config allows 0 (nothing saved); recall still keeps the last line
    box.add_history("h")
    assert box.history == ["h"]


def test_window_uses_max_commands_for_recall(qtbot, isolated_home):
    win = MainWindow(AppConfig.model_validate({"history": {"max_commands": 7}}))
    qtbot.addWidget(win)
    assert win.input.max_history == 7


@pytest.fixture
def profile_out():
    import io

    from somaari_terminal import profiling

    buf = io.StringIO()
    profiling.enable(buf)
    yield buf
    profiling.disable()


def input_lines(buf):
    return [line for line in buf.getvalue().splitlines() if " input #" in line]


def test_profile_times_each_input_without_its_text(qtbot, window, profile_out, launches):
    run_command(qtbot, window, "help")
    run_command(qtbot, window, "echo secret-word")
    route(qtbot, window, "https://example.org")
    builtin, shell, url = input_lines(profile_out)
    assert "input #1 builtin/user: · route " in builtin
    assert "input #2 shell/user: · route " in shell
    for step in ("policy", "job started", "first output", "done"):
        assert f" · {step} " in shell
    assert "input #3 url/detector:" in url and " · launched " in url
    assert "secret-word" not in profile_out.getvalue() and "example.org" not in url


def test_profile_times_ai_steps(qtbot, window, jev, gen, profile_out):
    jev.result = decision("shell_request", 0.95, risk=0.05)
    gen["openrouter"].replies = [proposal_json("echo hi", "Prints hi.")]
    route(qtbot, window, "say hi")
    (line,) = input_lines(profile_out)
    steps = ("route", "routing shown", "jev", "thinking shown", "proposal", "policy", "done")
    positions = [line.index(f" · {s} ") for s in steps]
    assert positions == sorted(positions)
    assert line.startswith("profile: input #1 shell_request/jev:")


def test_profile_waits_for_the_confirm_dialog(qtbot, window, profile_out):
    type_command(qtbot, window, "rm -r somewhere")
    qtbot.waitUntil(lambda: window.confirm_dialog is not None, timeout=3000)
    assert input_lines(profile_out) == []  # still waiting on the user
    window.confirm_dialog.reject()
    qtbot.waitUntil(lambda: bool(input_lines(profile_out)), timeout=3000)
    assert " · confirm shown " in input_lines(profile_out)[0]


def test_stop_ends_an_ai_timing(qtbot, window, jev, profile_out):
    release = threading.Event()

    class Slow(FakeClassifier):
        def classify(self, state):
            release.wait(5)
            return super().classify(state)

    window.jev = Slow(decision("web_search", 0.93))
    type_command(qtbot, window, "find Raspberry Pi Python tutorials")
    assert window.run_state is RunState.ROUTING
    type_command(qtbot, window, "echo too-soon")  # refused while busy: not timed
    window.stop_requested.emit()
    (line,) = input_lines(profile_out)
    assert line.startswith("profile: input #1 ") and " · stopped " in line
    release.set()
    qtbot.wait(200)  # the abandoned lookup finishing late adds nothing
    assert len(input_lines(profile_out)) == 1


# --- side panel: History + Favourites ----------------------------------------------------------


def favourites_file(home):
    return home / ".local" / "share" / "somaari-terminal" / "favourites.json"


def add_favourite(window, command):
    window.favourites.add(command)
    window.panel.refresh_favourites()


def test_panel_lists_commands_as_they_run(qtbot, window):
    assert not window.panel.isHidden() and window.panel_button.isChecked()
    run_command(qtbot, window, "echo one")
    run_command(qtbot, window, "echo two")
    assert window.panel.history_commands()[:2] == ["echo two", "echo one"]


def test_panel_limit_from_config(qtbot, isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    win = MainWindow(AppConfig.model_validate({"history": {"panel_commands": 2}}))
    qtbot.addWidget(win)
    win.input.set_history(["a", "b", "c"])
    win.panel.set_history(win.input.history)
    assert win.panel.history_commands() == ["c", "b"]
    win.apply_config(AppConfig.model_validate({"history": {"panel_commands": 1}}))
    assert win.panel.history_commands() == ["c"]


def test_click_inserts_into_input(qtbot, window):
    window.panel.insert_requested.emit("git status")
    assert window.input.text() == "git status"
    assert window.run_state is RunState.IDLE and "git status" not in window.output.toPlainText()


def test_double_click_runs_like_typed_input(qtbot, window):
    add_favourite(window, "echo from-favourite")
    window.panel.tabs.setCurrentIndex(1)
    qtbot.waitExposed(window)  # clicks are routed by position once the window is laid out
    lst = window.panel.fav_list
    rect = lst.visualItemRect(lst.item(0))
    # A real double-click starts with a press; QTest's mouseDClick sends only the DblClick event,
    # which item views ignore without a press on the same row first.
    qtbot.mouseClick(lst.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert window.input.text() == "echo from-favourite"  # the click alone only inserts
    qtbot.mouseDClick(lst.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    qtbot.waitUntil(lambda: "\nfrom-favourite\n" in window.output.toPlainText(), timeout=5000)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=5000)
    assert window.input.history[-1] == "echo from-favourite"  # recalled like typed input
    assert window.panel.history_commands()[0] == "echo from-favourite"


def test_run_from_panel_still_asks_before_risky_commands(qtbot, window, isolated_home):
    victim = isolated_home / "victim"
    victim.mkdir()
    window.run_from_panel("rm -rf victim")
    answer_dialog(qtbot, window, approve=False)
    assert victim.is_dir()


def test_run_from_panel_never_types_into_a_running_command(qtbot, window):
    type_command(qtbot, window, "sleep 5")
    qtbot.waitUntil(lambda: window.input.stdin_mode, timeout=3000)
    window.run_from_panel("echo nope")
    assert window.input.text() == ""
    assert "not inserted" in window.output.toPlainText()


def test_favourites_are_saved_off_the_gui_thread(qtbot, window, isolated_home):
    window.panel.toggle_favourite("docker ps -a")
    path = favourites_file(isolated_home)
    qtbot.waitUntil(path.exists, timeout=3000)
    assert json.loads(path.read_text()) == [{"name": "", "command": "docker ps -a"}]
    again = MainWindow(AppConfig())
    qtbot.addWidget(again)
    assert [f.command for f in again.favourites.items] == ["docker ps -a"]


def test_ctrl_b_toggles_and_remembers_the_panel(qtbot, window, isolated_home):
    config_file = isolated_home / ".config" / "somaari-terminal" / "config.yaml"
    qtbot.keyClick(window.input, Qt.Key.Key_B, CTRL)
    assert window.panel.isHidden() and not window.panel_button.isChecked()
    qtbot.waitUntil(lambda: config_file.exists() and "side_panel" in config_file.read_text())
    again = MainWindow(get_config())
    qtbot.addWidget(again)
    assert again.panel.isHidden()
    qtbot.mouseClick(window.panel_button, Qt.MouseButton.LeftButton)
    assert not window.panel.isHidden()


# --- keyboard: button shortcuts and moving between the command box and the panel ----------------

ALT = Qt.KeyboardModifier.AltModifier


def test_alt_r_runs_the_input(qtbot, window):
    qtbot.keyClicks(window.input, "echo alt-r")
    qtbot.keyClick(window.input, Qt.Key.Key_R, ALT)
    qtbot.waitUntil(lambda: "\nalt-r\n" in window.output.toPlainText(), timeout=5000)


def test_alt_s_stops_a_running_command(qtbot, window):
    type_command(qtbot, window, "sleep 5")
    qtbot.waitUntil(lambda: window.run_state is RunState.RUNNING, timeout=3000)
    with qtbot.waitSignal(window.stop_requested, timeout=2000):
        qtbot.keyClick(window.input, Qt.Key.Key_S, ALT)
    qtbot.waitUntil(lambda: window.run_state is RunState.IDLE, timeout=5000)


def test_settings_keys(qtbot, window):
    qtbot.keyClick(window.input, Qt.Key.Key_Comma, CTRL)
    assert window.settings_dialog is not None and window.settings_dialog.isVisible()
    window.settings_dialog.reject()
    qtbot.keyClick(window.input, Qt.Key.Key_T, ALT)  # mnemonic = animated click, ~100 ms later
    qtbot.waitUntil(window.settings_dialog.isVisible, timeout=2000)
    window.settings_dialog.reject()


def test_alt_p_toggles_the_panel(qtbot, window):
    qtbot.keyClick(window.input, Qt.Key.Key_P, ALT)  # mnemonic = animated click, ~100 ms later
    qtbot.waitUntil(window.panel.isHidden, timeout=2000)
    assert not window.panel_button.isChecked()
    qtbot.keyClick(window.input, Qt.Key.Key_P, ALT)
    qtbot.waitUntil(lambda: not window.panel.isHidden(), timeout=2000)
    assert window.panel_button.isChecked()


def test_ctrl_2_3_1_move_between_areas(qtbot, window):
    qtbot.waitExposed(window)
    window.input.set_history(["ls"])
    window.panel.set_history(window.input.history)
    add_favourite(window, "uptime")
    qtbot.keyClick(window.input, Qt.Key.Key_B, CTRL)  # hidden: Ctrl+2 shows it again
    assert window.panel.isHidden()
    qtbot.keyClick(window.input, Qt.Key.Key_2, CTRL)
    assert not window.panel.isHidden() and window.panel.history_list.hasFocus()
    qtbot.keyClick(window.panel.history_list, Qt.Key.Key_3, CTRL)
    assert window.panel.fav_list.hasFocus()
    assert window.panel.fav_list.currentItem().data(Qt.ItemDataRole.UserRole) == "uptime"
    qtbot.keyClick(window.panel.fav_list, Qt.Key.Key_1, CTRL)
    assert window.input.hasFocus()
    qtbot.keyClick(window.input, Qt.Key.Key_3, CTRL)
    qtbot.keyClick(window.panel.fav_list, Qt.Key.Key_Escape)
    assert window.input.hasFocus()


def test_f6_cycles(qtbot, window):
    qtbot.waitExposed(window)
    window.input.setFocus()
    qtbot.keyClick(window.input, Qt.Key.Key_F6)
    assert window.output.hasFocus()
    qtbot.keyClick(window.output, Qt.Key.Key_F6)
    assert window.panel.history_list.hasFocus()
    qtbot.keyClick(window.panel.history_list, Qt.Key.Key_F6)
    assert window.input.hasFocus()
    qtbot.keyClick(window.input, Qt.Key.Key_F6, Qt.KeyboardModifier.ShiftModifier)
    assert window.panel.history_list.hasFocus()


def test_keyboard_insert_then_run_a_favourite(qtbot, window):
    qtbot.waitExposed(window)
    add_favourite(window, "echo by-keyboard")
    qtbot.keyClick(window.input, Qt.Key.Key_3, CTRL)
    lst = window.panel.fav_list
    qtbot.keyClick(lst, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert window.input.text() == "echo by-keyboard" and window.input.hasFocus()
    assert window.run_state is RunState.IDLE
    window.input.clear()
    qtbot.keyClick(window.input, Qt.Key.Key_3, CTRL)
    qtbot.keyClick(lst, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: "\nby-keyboard\n" in window.output.toPlainText(), timeout=5000)


def test_ctrl_4_focuses_output_and_f6_cycles(qtbot, window):
    qtbot.waitExposed(window)
    if not window.panel.isHidden():
        window.toggle_panel()
    window.input.setFocus()
    qtbot.keyClick(window.input, Qt.Key.Key_4, CTRL)
    assert window.output.hasFocus()
    qtbot.keyClick(window.output, Qt.Key.Key_F6)  # panel hidden: input <-> output
    assert window.input.hasFocus()
    qtbot.keyClick(window.input, Qt.Key.Key_F6)
    assert window.output.hasFocus()
    window.toggle_panel()
    window.output.setFocus()
    qtbot.keyClick(window.output, Qt.Key.Key_F6)
    assert window.panel.history_list.hasFocus()
    qtbot.keyClick(window.panel.history_list, Qt.Key.Key_F6, Qt.KeyboardModifier.ShiftModifier)
    assert window.output.hasFocus()


def test_keyboard_select_and_copy_in_output(qtbot, window):
    clipboard = QGuiApplication.clipboard()
    clipboard.setText("")
    window.output.clear()
    window.output.append("abcdef")
    window.output.moveCursor(QTextCursor.MoveOperation.Start)
    window.output.setFocus()
    for _ in range(3):
        qtbot.keyClick(window.output, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    qtbot.keyClick(window.output, Qt.Key.Key_C, CTRL)
    assert clipboard.text() == "abc"
    clipboard.setText("")
    qtbot.keyClick(window.output, Qt.Key.Key_Insert, CTRL)
    assert clipboard.text() == "abc"
    assert window.input.text() == ""


def test_bare_modifier_keys_keep_focus_in_output(qtbot, window):
    window.output.setFocus()
    for key in (Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Meta):
        qtbot.keyPress(window.output, key)
        qtbot.keyRelease(window.output, key)
    assert window.output.hasFocus()


def test_ctrl_c_in_output_without_selection_does_not_stop(qtbot, window):
    window.output.append("abc")
    window.output.moveCursor(QTextCursor.MoveOperation.Start)
    window.output.setFocus()
    with qtbot.assertNotEmitted(window.stop_requested):
        qtbot.keyClick(window.output, Qt.Key.Key_C, CTRL)


def test_esc_and_ctrl_1_leave_output(qtbot, window):
    qtbot.waitExposed(window)
    window.output.setFocus()
    qtbot.keyClick(window.output, Qt.Key.Key_Escape)
    assert window.input.hasFocus()
    window.output.setFocus()
    qtbot.keyClick(window.output, Qt.Key.Key_1, CTRL)
    assert window.input.hasFocus()


def test_new_output_keeps_the_selection(qtbot, window):
    window.output.clear()
    window.output.append("abc\ndef")
    window.output.setFocus()
    qtbot.keyClick(window.output, Qt.Key.Key_A, CTRL)
    assert window.output.textCursor().selectedText() == "abc def"
    window.output.feed("\nmore")
    window.output.append_line("tail")
    assert window.output.textCursor().selectedText() == "abc def"
    window.output.moveCursor(QTextCursor.MoveOperation.Start)
    qtbot.keyClick(window.output, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    window.output.feed("x")
    assert window.output.textCursor().selectedText() == "a"


def coloured_rows(n):
    return "".join(f"\x1b[34md{i}\x1b[0m \x1b[1;32mx{i}\x1b[0m f{i}\n" for i in range(n))


def test_coloured_batch_in_one_feed_keeps_the_selection(window):
    """Many colour spans and a \\r redraw in one chunk (rendered as one edit block)."""
    view = window.output
    view.clear()
    view.append("keep")
    view.selectAll()
    view.feed("\n" + coloured_rows(20) + "10%\r100%\n")
    view.end_stream()
    text = view.toPlainText()
    assert text == "keep\n" + "".join(f"d{i} x{i} f{i}\n" for i in range(20)) + "100%\n"
    cursor = QTextCursor(view.document())
    cursor.setPosition(text.rindex("x19") + 1)
    assert cursor.charFormat().fontWeight() == QFont.Weight.Bold
    assert view.textCursor().selectedText() == "keep"


def test_coloured_batch_trims_scrollback(qtbot):
    win = MainWindow(AppConfig.model_validate({"terminal": {"scrollback_lines": 100}}))
    qtbot.addWidget(win)
    win.output.feed(coloured_rows(150))
    win.output.end_stream()
    assert win.output.document().blockCount() == 100
    assert win.output.toPlainText().endswith("d149 x149 f149\n")


def test_ctrl_l_still_clears_output(qtbot, window):
    window.output.append("junk")
    qtbot.keyClick(window.input, Qt.Key.Key_L, CTRL)
    assert window.output.toPlainText() == ""
