#!/usr/bin/env python3
"""Remove the parts of PySide6 that somaari-terminal never loads (run by `install.sh --slim`).

    scripts/slim_qt.py [--dry-run] [--pyside DIR]

PySide6-Essentials ships Designer, Linguist, the QML/Quick stack and build-time files next to
QtCore/QtGui/QtWidgets; on the Pi that is ~150 MB of the ~250 MB package. The removal is checked
before it is final: the files are first moved aside, then no Qt library or plugin left may lose a
library it needs (ldd) and an offscreen QApplication must start and render an SVG.
If either fails, everything is moved back. pip does not know about the removal; a reinstall or
upgrade of PySide6 restores the files, and install.sh re-runs this while .venv/.somaari-slim
exists. Undo: `.venv/bin/pip install --force-reinstall --no-deps PySide6-Essentials`.
Standard library only.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path

# Globs relative to the PySide6 package dir. Kept on purpose: QtCore/Gui/Widgets, QtTest
# (pytest-qt), Svg (the window icon), OpenGL/EGL/Wayland/XCB libs (platform plugins), ICU (QtCore).
REMOVE = (
    # Qt tools and build-time files: Designer, Linguist, QML tooling, headers, shiboken glue
    "assistant",
    "designer",
    "linguist",
    "lrelease",
    "lupdate",
    "qmlformat",
    "qmllint",
    "qmlls",
    "svgtoqml",
    "include",
    "typesystems",
    "glue",
    "Qt/libexec",
    "Qt/metatypes",
    # QML/Quick, Designer, Help, Sql, UiTools and the QtOpenGL bindings: never imported
    "Qt/qml",
    "Qt/translations",
    "libpyside6qml.abi3.so*",
    "QtQml.*",
    "QtQuick*.*",
    "QtDesigner.*",
    "QtHelp.*",
    "QtSql.*",
    "QtUiTools.*",
    "QtOpenGL.*",
    "QtOpenGLWidgets.*",
    "QtExampleIcons.*",
    "Qt/lib/libQt6Qml*",
    "Qt/lib/libQt6Quick*",
    "Qt/lib/libQt6Labs*",
    "Qt/lib/libQt6Designer*",
    "Qt/lib/libQt6Help.*",
    "Qt/lib/libQt6Sql.*",
    "Qt/lib/libQt6UiTools.*",
    "Qt/lib/libQt6OpenGLWidgets.*",
    "Qt/lib/libQt6WaylandCompositor*",
    "Qt/lib/libQt6WaylandEglCompositor*",
    "Qt/plugins/designer",
    "Qt/plugins/qmltooling",
    "Qt/plugins/sqldrivers",
    "Qt/plugins/wayland-graphics-integration-server",
)

MARKER = ".somaari-slim"  # in the venv root: install.sh re-slims after every pip install

SMOKE = """
from PySide6.QtCore import QByteArray
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
import importlib.util
if importlib.util.find_spec("PySide6.QtTest"):
    import PySide6.QtTest
app = QApplication([])
svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>'
assert not QImage.fromData(QByteArray(svg), "SVG").isNull(), "SVG image plugin failed"
"""


def pyside_dir() -> Path:
    import importlib.util

    spec = importlib.util.find_spec("PySide6")
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit("slim_qt: PySide6 is not installed in this Python")
    return Path(next(iter(spec.submodule_search_locations)))


def plan(root: Path) -> list[Path]:
    """What would be removed: existing REMOVE matches, plus type stubs of modules that go."""
    found: set[Path] = set()
    for pattern in REMOVE:
        found.update(root.glob(pattern))
    gone = {p.name.split(".")[0] for p in found if p.parent == root}
    for stub in root.glob("*.pyi"):
        name = stub.stem
        if not name.startswith("__") and (name in gone or not any(root.glob(f"{name}.*.so*"))):
            found.add(stub)  # stubs for Qt add-ons this package doesn't even include
    return sorted(found)


def size(path: Path) -> int:
    if path.is_symlink() or path.is_file():
        return path.lstat().st_size
    return sum(p.lstat().st_size for p in path.rglob("*") if p.is_file() or p.is_symlink())


def _elf_files(root: Path) -> Iterable[Path]:
    yield from root.glob("*.so*")
    for sub in ("Qt/lib", "Qt/plugins"):
        yield from (p for p in (root / sub).rglob("*.so*") if p.is_file())


def missing_libs(root: Path) -> set[str]:
    """`file needs lib` for every library a Qt library/plugin here can't resolve (ldd)."""
    missing: set[str] = set()
    for elf in _elf_files(root):
        out = subprocess.run(  # noqa: S603 - fixed tool, our own package files
            ["ldd", str(elf)],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
        rel = elf.relative_to(root)
        missing.update(
            f"{rel} needs {line.split()[0]}" for line in out.splitlines() if "not found" in line
        )
    return missing


def smoke(root: Path) -> str | None:
    """Start an offscreen QApplication with the PySide6 at root; None if it works."""
    path = os.pathsep.join(filter(None, [str(root.parent), os.environ.get("PYTHONPATH")]))
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": path}
    result = subprocess.run(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", SMOKE], capture_output=True, text=True, env=env, timeout=60
    )
    if result.returncode != 0:
        lines = (result.stderr or result.stdout).strip().splitlines()
        return f"Qt smoke test failed: {lines[-1] if lines else result.returncode}"
    return None


def slim(
    root: Path,
    libs: Callable[[Path], set[str]] = missing_libs,
    run_smoke: Callable[[Path], str | None] = smoke,
) -> tuple[int, str | None]:
    """Remove plan(root) if nothing new is left unresolved and Qt still starts.

    (bytes freed, None), or (0, why) with everything put back. Libraries that were already
    missing (e.g. the virtual keyboard plugin's, which PySide6 doesn't ship) don't count.
    """
    paths = plan(root)
    if not paths:
        return 0, None
    freed = sum(size(p) for p in paths)
    before = libs(root)
    trash = Path(tempfile.mkdtemp(prefix=".pyside6-slim-", dir=root.parent))  # same filesystem
    moved: list[tuple[Path, Path]] = []
    why: str | None = "interrupted"
    try:
        for p in paths:
            dest = trash / p.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            p.rename(dest)
            moved.append((p, dest))
        new = sorted(libs(root) - before)
        why = new[0] if new else run_smoke(root)
    finally:
        if why:
            for p, dest in reversed(moved):
                dest.rename(p)
        shutil.rmtree(trash, ignore_errors=True)
    return (0, why) if why else (freed, None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="list what would go, change nothing")
    parser.add_argument("--pyside", type=Path, help="PySide6 package dir (default: this Python's)")
    args = parser.parse_args(argv)
    root = args.pyside or pyside_dir()
    if args.dry_run:
        paths = plan(root)
        for p in paths:
            print(f"{size(p) / 1e6:8.1f} MB  {p.relative_to(root)}")
        print(f"{sum(size(p) for p in paths) / 1e6:8.1f} MB  total")
        return 0
    if shutil.which("ldd") is None:
        print("slim_qt: ldd not found (apt: libc-bin); PySide6 left as installed", file=sys.stderr)
        return 1
    freed, why = slim(root)
    if why:
        print(f"slim_qt: kept PySide6 as installed ({why})", file=sys.stderr)
        return 1
    if freed:
        print(f"slim_qt: removed {freed / 1e6:.0f} MB of unused PySide6 files")
    else:
        print("slim_qt: PySide6 is already slim")
    return 0


if __name__ == "__main__":
    sys.exit(main())
