#!/usr/bin/env python3
"""Render the screenshots in docs/images/ for docs/GUIDE.md from the real main window.

Runs offscreen with HOME and XDG dirs in a throwaway folder of sample files, fake Jev and
generator answers (no network, no keys), and launches recorded instead of run, so nothing opens
on the desktop and nothing about this machine (user, host, files) ends up in the pictures.
Only harmless read-only commands (ls, df) really run.

    .venv/bin/python scripts/screenshots.py            # writes docs/images/*.png
    .venv/bin/python scripts/screenshots.py --out DIR
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))  # canned Jev/generator fakes shared with the tests

WIDTH = 1000
TALL, SHORT = 480, 340  # window heights: the overview, one request
DIALOG_SHADE = 110  # alpha of the dimming behind a dialog
DIALOG_TOP = 150  # px: keeps a dialog off the first output lines


FAN_CURVE = """\
import sys

CURVE = [(40, 0), (50, 30), (60, 55), (70, 80), (75, 100)]

print("temp °C   fan %")
for temp, fan in CURVE:
    print(f"{temp:>6}   {fan:>5}")
"""

FAVOURITES = [
    {"name": "Fan curve", "command": "python3 fan_curve.py"},
    {"name": "Disk space", "command": "df -h /"},
    {"name": "Pi temperature", "command": "vcgencmd measure_temp"},
    {"name": "", "command": "docker ps"},
]

EXIT_137 = [
    "Exit code **137** means the process was killed with signal 9 (`SIGKILL`): ",
    "128 + 9 = 137.\n\n",
    "On a Raspberry Pi this is usually the kernel's out-of-memory killer. ",
    "Check with `dmesg | grep -i oom` or `journalctl -k | grep -i oom`.\n\n",
    "To fix it: free memory (stop unused containers), add swap, or limit the job's memory.",
]


def setup_home(home: Path) -> Path:
    """Sample files the pictures show; returns the folder the window starts in."""
    project = home / "projects" / "pi-fan"
    for rel in (
        "projects/pi-fan/README.md",
        "projects/pi-fan/requirements.txt",
        "projects/pi-fan/tests/test_curve.py",
        "projects/pi-fan/tests/conftest.py",
        "Downloads/pi5-datasheet.pdf",
        "Downloads/fan-case.stl",
        "Documents/notes.md",
    ):
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("sample\n")
    (project / "fan_curve.py").write_text(FAN_CURVE)
    yesterday = time.time() - 26 * 3600
    os.utime(home / "Downloads/pi5-datasheet.pdf", (yesterday, yesterday))
    data = home / ".local" / "share" / "somaari-terminal"
    data.mkdir(parents=True)
    (data / "favourites.json").write_text(json.dumps(FAVOURITES))
    return project


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "images")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="somaari-shots-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        os.environ.update(
            HOME=str(home),
            XDG_CONFIG_HOME=str(home / ".config"),
            XDG_DATA_HOME=str(home / ".local" / "share"),
            QT_QPA_PLATFORM="offscreen",
        )
        for key in ("TYPESAFE_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY"):
            os.environ.pop(key, None)
        start = setup_home(home)
        os.chdir(start)
        return Shooter(home, start, args.out).run()


class Shooter:
    def __init__(self, home: Path, start: Path, out: Path):
        from generator_fakes import OPENROUTER_KEY
        from jev_fakes import TEST_KEY
        from PySide6.QtWidgets import QApplication

        from somaari_terminal import openers
        from somaari_terminal.gui import main_window as main_window_mod

        self.launches: list[list[str]] = []
        openers.spawn_detached = lambda argv, cwd, env: self.launches.append(list(argv))
        main_window_mod.launch_in_terminal = lambda *a, **kw: None
        # Fake keys so the status bar reads "ready"; every client is a fake, nothing is sent.
        os.environ["TYPESAFE_API_KEY"] = TEST_KEY
        os.environ["OPENROUTER_API_KEY"] = OPENROUTER_KEY
        self.app = QApplication.instance() or QApplication(["somaari-terminal"])
        self.home, self.start, self.out = home, start, out

    def window(self, panel: bool = False, height: int = SHORT):
        from generator_fakes import fake_generator
        from jev_fakes import FakeClassifier, decision

        from somaari_terminal.config import get_config
        from somaari_terminal.gui.main_window import MainWindow

        win = MainWindow(get_config())
        win._user, win._host = "pi", "raspberrypi"
        win.set_cwd(self.start)
        win.jev = FakeClassifier(decision("shell_request", 0.93))
        win.generator = fake_generator()
        win._init_generator_status()
        win.resize(WIDTH, height)
        win.show()
        win.panel.setVisible(panel)
        self.wait()
        return win

    def wait(self, until=None, timeout: float = 5.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.app.processEvents()
            if until is not None and until():
                break
            time.sleep(0.02)
        for _ in range(5):
            self.app.processEvents()

    def type(self, win, text: str) -> None:
        """Typed and Enter pressed, like a user: the command lands in History too."""
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        from somaari_terminal.gui.main_window import RunState

        win.input.setFocus()
        QTest.keyClicks(win.input, text)
        QTest.keyClick(win.input, Qt.Key.Key_Return)
        self.wait(lambda: win.run_state is RunState.IDLE and win.confirm_dialog is None)

    def save(self, image, name: str) -> None:
        path = self.out / name
        from PySide6.QtWidgets import QWidget

        if isinstance(image, QWidget):
            image = image.grab()
        image.save(str(path))
        print(f"wrote {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")

    def with_dialog(self, win, dialog):
        """The window dimmed, with the dialog drawn centred on it (offscreen has no compositor)."""
        from PySide6.QtGui import QColor, QPainter

        shot = win.grab()
        box = dialog.grab()
        painter = QPainter(shot)
        painter.fillRect(shot.rect(), QColor(0, 0, 0, DIALOG_SHADE))
        x = (shot.width() - box.width()) // 2
        y = max((shot.height() - box.height()) // 2, DIALOG_TOP)  # below the proposal
        painter.drawPixmap(x, y, box)
        painter.end()
        return shot

    def run(self) -> int:
        from generator_fakes import FakeProvider, fake_generator, proposal_json
        from jev_fakes import decision

        free_model = "meta-llama/llama-3.3-70b-instruct:free"

        # The window: two commands, History and Favourites in the side panel.
        win = self.window(panel=True, height=TALL)
        self.type(win, "ls")
        self.type(win, "python3 fan_curve.py")
        self.save(win, "overview.png")
        win.panel.focus_tab(1)
        self.wait(timeout=0.2)
        self.save(win.panel, "favourites.png")
        win.close()

        # Plain English → AI command → policy says read-only → runs.
        win = self.window()
        win.generator = fake_generator(
            openrouter=FakeProvider(
                "openrouter",
                replies=[proposal_json("find . -name '*.py'", "Lists Python files below here.")],
                model=free_model,
            ),
            anthropic=FakeProvider("anthropic"),
        )
        self.type(win, "show me the python files here")
        self.save(win, "ai-command.png")
        win.close()

        # open …: Jev picks one of the real files by id.
        win = self.window()
        win.jev.result = decision("open_file", 0.95)
        win.jev.target = lambda ids: target_for(win.jev, "pi5-datasheet")
        self.type(win, "open the pdf I downloaded yesterday")
        self.save(win, "open-file.png")
        win.close()

        # A question: streamed answer, nothing runs.
        win = self.window()
        win.jev.result = decision("ask_ai", 0.94)
        win.generator = fake_generator(
            openrouter=FakeProvider("openrouter", chunks=EXIT_137, model=free_model),
            anthropic=FakeProvider("anthropic"),
        )
        self.type(win, "what does exit code 137 mean?")
        self.save(win, "ask-ai.png")
        win.close()

        # Not sure: the chooser.
        win = self.window()
        win.jev.result = decision("web_search", 0.55, p=0.55)
        self.type(win, "pi fan")
        self.save(win, "chooser.png")
        win.close()

        # An AI command that changes things: the confirm dialog.
        win = self.window(height=TALL)
        win.generator = fake_generator(
            openrouter=FakeProvider(
                "openrouter",
                replies=[
                    proposal_json(
                        "docker image prune -a",
                        "Removes every image no container uses, to free disk space.",
                    )
                ],
                model=free_model,
            ),
            anthropic=FakeProvider("anthropic"),
        )
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        QTest.keyClicks(win.input, "free up space from old docker images")
        QTest.keyClick(win.input, Qt.Key.Key_Return)
        self.wait(lambda: win.confirm_dialog is not None and win.confirm_dialog.isVisible())
        self.wait(timeout=0.2)
        self.save(self.with_dialog(win, win.confirm_dialog), "confirm.png")
        win.confirm_dialog.reject()
        self.wait(timeout=0.2)
        win.close()

        # Settings: the AI tab.
        from PySide6.QtWidgets import QTabWidget

        win = self.window()
        win.open_settings()
        dialog = win.settings_dialog
        tabs = dialog.findChild(QTabWidget)
        tabs.setCurrentIndex(1)
        dialog.adjustSize()
        self.wait(timeout=0.2)
        self.save(dialog, "settings.png")
        dialog.reject()
        win.close()

        return 0


def target_for(fake, needle: str) -> dict:
    """A target() answer naming the candidate whose label contains `needle`."""
    candidates = fake.target_states[-1]["candidates"]
    choice = next(cid for cid, label in candidates.items() if needle in label)
    return {"choice": choice, "confidence": 0.97, "exists": 0.96, "p": 0.97}


if __name__ == "__main__":
    sys.exit(main())
