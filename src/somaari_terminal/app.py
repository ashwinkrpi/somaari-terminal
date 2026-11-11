"""Bootstrap: config, logging and keys for any front end (prepare), then the GUI (run).

Qt is imported lazily, in run() only, so the CLI front end never loads it.
"""

from __future__ import annotations

import logging
import os
import signal
import sys

from somaari_terminal import profiling
from somaari_terminal.ai.decision_log import setup_decision_log
from somaari_terminal.config import (
    APP_NAME,
    DEFAULT_CONFIG_PATH,
    AppConfig,
    ConfigError,
    get_config,
    migrate_legacy_dirs,
)
from somaari_terminal.envfile import load_api_keys
from somaari_terminal.logging_setup import setup_logging

# Same SVG the .desktop entry uses (install.sh).
ICON_PATH = DEFAULT_CONFIG_PATH.parents[1] / "assets" / f"{APP_NAME}.svg"


def has_display() -> bool:
    return any(os.environ.get(v) for v in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"))


def prepare() -> AppConfig:
    """What every front end needs before it starts: migrated dirs, config, logging, API keys.

    Raises ConfigError (nothing is set up then).
    """
    migration_notes = migrate_legacy_dirs()  # before the first config read
    cfg = get_config()
    profiling.phase("config loaded")
    setup_logging(cfg)
    for note in migration_notes:
        logging.getLogger(__name__).warning(note)
    setup_decision_log(cfg)
    load_api_keys()  # only the three known keys; never overrides the environment
    profiling.phase("logging + keys")
    return cfg


def run(argv: list[str] | None = None) -> int:
    if not has_display():
        print(
            "somaari-terminal: no display found. From SSH, target the Pi desktop with DISPLAY=:0"
            " or use the command-line mode: somaari-terminal --cli",
            file=sys.stderr,
        )
        return 1
    try:
        cfg = prepare()
    except ConfigError as e:
        print(f"somaari-terminal: {e}", file=sys.stderr)
        return 2

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from somaari_terminal.gui.main_window import MainWindow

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
