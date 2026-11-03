"""GUI bootstrap (app.run) without entering a real event loop."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from somaari_terminal import app
from somaari_terminal.gui.main_window import MainWindow


def test_run_without_display_exits_1(monkeypatch, capsys):
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"):
        monkeypatch.delenv(var, raising=False)
    assert app.run() == 1
    assert "DISPLAY=:0" in capsys.readouterr().err


def test_run_invalid_config_exits_2(user_config_file, monkeypatch, capsys):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    user_config_file.write_text("ui:\n  font_size: 1\n")
    assert app.run() == 2
    assert "ui.font_size" in capsys.readouterr().err


def test_run_shows_main_window(qtbot, monkeypatch, isolated_home):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app.signal, "signal", lambda *a: None)  # keep pytest's SIGINT handler
    monkeypatch.setattr(QApplication, "exec", lambda *a: 0)
    assert app.run() == 0
    windows = [w for w in QApplication.topLevelWidgets() if isinstance(w, MainWindow)]
    assert any(w.isVisible() for w in windows)
    assert not QApplication.windowIcon().isNull()
    for w in windows:
        w.close()
    assert (isolated_home / ".local" / "share" / "somaari-terminal" / "logs").is_dir()


def test_profile_logs_startup_phases(qtbot, monkeypatch, isolated_home):
    import io

    from somaari_terminal import profiling

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app.signal, "signal", lambda *a: None)
    monkeypatch.setattr(QApplication, "exec", lambda *a: 0)
    buf = io.StringIO()
    profiling.enable(buf)
    try:
        assert app.run() == 0
        qtbot.waitUntil(lambda: "first frame" in buf.getvalue(), timeout=3000)
    finally:
        profiling.disable()
        for w in QApplication.topLevelWidgets():
            if isinstance(w, MainWindow):
                w.close()
    phases = [line.split(" startup ")[1].split(" ")[0] for line in buf.getvalue().splitlines()]
    assert phases[:3] == ["config", "logging", "gui"]
    assert "window" in phases and phases[-1] == "first"
    assert buf.getvalue().rstrip().endswith("MB")  # RSS on the first-frame line
