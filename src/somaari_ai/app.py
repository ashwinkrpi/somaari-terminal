"""GUI bootstrap: config, logging, QApplication, main window. Qt is imported lazily here."""

from __future__ import annotations

import os
import signal
import sys

from somaari_ai import profiling
from somaari_ai.ai.decision_log import setup_decision_log
from somaari_ai.config import APP_NAME, DEFAULT_CONFIG_PATH, ConfigError, get_config
from somaari_ai.envfile import load_api_keys
from somaari_ai.logging_setup import setup_logging

# Same SVG the .desktop entry uses (install.sh).
ICON_PATH = DEFAULT_CONFIG_PATH.parents[1] / "assets" / f"{APP_NAME}.svg"


def has_display() -> bool:
    return any(os.environ.get(v) for v in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"))


def run(argv: list[str] | None = None) -> int:
    if not has_display():
        print(
            "somaari-ai: no display found. From SSH, target the Pi desktop with DISPLAY=:0",
            file=sys.stderr,
        )
        return 1
    try:
        cfg = get_config()
    except ConfigError as e:
        print(f"somaari-ai: {e}", file=sys.stderr)
        return 2
    profiling.phase("config loaded")
    setup_logging(cfg)
    setup_decision_log(cfg)
    load_api_keys()  # only the three known keys; never overrides the environment
    profiling.phase("logging + keys")

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from somaari_ai.gui.main_window import MainWindow

    profiling.phase("gui modules imported")
    app = QApplication.instance() or QApplication([sys.argv[0], *(argv or [])])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName(APP_NAME)
    if ICON_PATH.is_file():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    # Qt's event loop never returns to Python for SIGINT; let Ctrl+C in the launching shell quit.
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    profiling.phase("QApplication")
    window = MainWindow(cfg)
    profiling.phase("window built")
    window.show()
    profiling.phase("show() returned")
    if profiling.enabled():
        _watch_first_frame(window)
    return app.exec()


def _watch_first_frame(window) -> None:
    """--profile: log when the window is first exposed (mapped on screen) and first painted."""
    from PySide6.QtCore import QEvent, QObject, QTimer

    class ExposeWatcher(QObject):
        def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt override)
            if event.type() == QEvent.Type.Expose and obj.isExposed():
                obj.removeEventFilter(self)
                profiling.phase("window exposed")
                # The first frame is painted in the same event-loop pass as the expose.
                QTimer.singleShot(0, lambda: profiling.phase("first frame (idle)", rss=True))
            return False

    handle = window.windowHandle()
    if handle is None:
        return
    window._expose_watcher = ExposeWatcher(window)  # kept alive with the window
    handle.installEventFilter(window._expose_watcher)
