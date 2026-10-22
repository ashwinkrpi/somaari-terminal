"""scripts/slim_qt.py: what `install.sh --slim` removes from PySide6, and that a failed check
puts everything back. Fake package trees in tmp_path; the real venv is only read (ldd)."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "slim_qt.py"
sys.path.insert(0, str(SCRIPT.parent))
import slim_qt  # noqa: E402

KEEP = [
    "__init__.py",
    "__feature__.pyi",
    "QtCore.abi3.so",
    "QtCore.pyi",
    "QtGui.abi3.so",
    "QtGui.pyi",
    "QtWidgets.abi3.so",
    "QtWidgets.pyi",
    "QtTest.abi3.so",
    "QtTest.pyi",
    "QtSvg.abi3.so",
    "libpyside6.abi3.so.6.8",
    "support/__init__.py",
    "Qt/lib/libQt6Core.so.6",
    "Qt/lib/libicudata.so.73",
    "Qt/lib/libQt6Svg.so.6",
    "Qt/lib/libQt6OpenGL.so.6",
    "Qt/lib/libQt6XcbQpa.so.6",
    "Qt/lib/libQt6WaylandClient.so.6",
    "Qt/plugins/platforms/libqxcb.so",
    "Qt/plugins/imageformats/libqsvg.so",
]
REMOVED = [
    "lupdate",
    "designer",
    "include/QtCore/qglobal.h",
    "QtQml.abi3.so",
    "QtQml.pyi",
    "QtQuickWidgets.abi3.so",
    "QtOpenGL.abi3.so",
    "QtOpenGL.pyi",
    "Qt3DCore.pyi",  # stub for an add-on the package doesn't include
    "libpyside6qml.abi3.so.6.8",
    "Qt/lib/libQt6Quick.so.6",
    "Qt/lib/libQt6QmlCompiler.so.6",
    "Qt/lib/libQt6WaylandCompositor.so.6",
    "Qt/qml/QtQuick/qmldir",
    "Qt/translations/qtbase_de.qm",
    "Qt/plugins/qmltooling/libqmldbg_debugger.so",
]


@pytest.fixture
def pyside(tmp_path):
    root = tmp_path / "site-packages" / "PySide6"
    for rel in KEEP + REMOVED:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"x" * 10)
    return root


def files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


def no_missing(_root: Path) -> set[str]:
    return set()


def ok(_root: Path) -> None:
    return None


def test_plan_removes_unused_parts_and_keeps_what_the_app_loads(pyside):
    planned = slim_qt.plan(pyside)
    covered = {
        str(f.relative_to(pyside))
        for p in planned
        for f in ([p] if p.is_file() else p.rglob("*"))
        if f.is_file()
    }
    assert covered == set(REMOVED)


def test_slim_removes_the_plan_and_leaves_no_trash(pyside):
    freed, why = slim_qt.slim(pyside, libs=no_missing, run_smoke=ok)
    assert why is None
    assert freed == 10 * len(REMOVED)
    assert files(pyside) == set(KEEP)
    assert [p.name for p in pyside.parent.iterdir()] == ["PySide6"]
    assert slim_qt.slim(pyside, libs=no_missing, run_smoke=ok) == (0, None)  # idempotent


def test_new_missing_library_puts_everything_back(pyside):
    def libs(root: Path) -> set[str]:
        old = {"Qt/plugins/platforminputcontexts/x.so needs libQt6VirtualKeyboard.so.6"}
        if (root / "Qt/lib/libQt6Quick.so.6").exists():
            return old
        return old | {"Qt/plugins/platforms/libqxcb.so needs libQt6Quick.so.6"}

    before = files(pyside)
    freed, why = slim_qt.slim(pyside, libs=libs, run_smoke=ok)
    assert (freed, why) == (0, "Qt/plugins/platforms/libqxcb.so needs libQt6Quick.so.6")
    assert files(pyside) == before
    assert [p.name for p in pyside.parent.iterdir()] == ["PySide6"]


def test_library_missing_before_slimming_does_not_count(pyside):
    def libs(_root: Path) -> set[str]:
        return {"Qt/plugins/platforminputcontexts/x.so needs libQt6VirtualKeyboard.so.6"}

    assert slim_qt.slim(pyside, libs=libs, run_smoke=ok)[1] is None


def test_failed_smoke_test_puts_everything_back(pyside):
    seen = []

    def smoke(root: Path) -> str:
        seen.append(files(root))
        return "Qt smoke test failed: boom"

    before = files(pyside)
    assert slim_qt.slim(pyside, libs=no_missing, run_smoke=smoke) == (
        0,
        "Qt smoke test failed: boom",
    )
    assert seen == [set(KEEP)]  # the smoke test ran against the slimmed tree
    assert files(pyside) == before


def test_interrupted_check_puts_everything_back(pyside):
    def smoke(_root: Path) -> None:
        raise KeyboardInterrupt

    before = files(pyside)
    with pytest.raises(KeyboardInterrupt):
        slim_qt.slim(pyside, libs=no_missing, run_smoke=smoke)
    assert files(pyside) == before
    assert [p.name for p in pyside.parent.iterdir()] == ["PySide6"]


def test_dry_run_lists_and_changes_nothing(pyside, capsys):
    before = files(pyside)
    assert slim_qt.main(["--dry-run", "--pyside", str(pyside)]) == 0
    out = capsys.readouterr().out
    assert "lupdate" in out and "Qt/qml" in out and out.rstrip().endswith("total")
    assert "QtCore" not in out
    assert files(pyside) == before


def test_installer_offers_slim():
    out = subprocess.run(  # noqa: S603 - fixed script from this repo
        ["bash", str(REPO / "install.sh"), "--help"],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout
    assert "--slim" in out


# --- the real PySide6 in this venv (read only) ----------------------------------------------


def test_plan_keeps_every_qt_module_the_app_and_tests_import():
    root = slim_qt.pyside_dir()
    planned = {p.name.split(".")[0] for p in slim_qt.plan(root) if p.parent == root}
    used = set(re.findall(r"PySide6\.(Qt\w+)", _sources()))
    assert used, "no PySide6 imports found"
    assert not (used | {"QtTest"}) & planned


@pytest.mark.skipif(shutil.which("ldd") is None, reason="needs ldd")
def test_plan_removes_no_library_a_kept_qt_library_or_plugin_needs():
    root = slim_qt.pyside_dir()
    planned = slim_qt.plan(root)
    gone = [p.resolve() for p in planned]

    def removed(path: Path) -> bool:
        return any(path == g or g in path.parents for g in gone)

    kept = [p for p in slim_qt._elf_files(root) if not removed(p.resolve())]
    assert kept
    for elf in kept:
        out = subprocess.run(  # noqa: S603 - fixed tool, our own venv's files
            ["ldd", str(elf)],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
        for m in re.finditer(r"=> (/\S+)", out):
            assert not removed(Path(m.group(1)).resolve()), f"{elf.name} needs {m.group(1)}"


def _sources() -> str:
    paths = [*(REPO / "src").rglob("*.py"), *(REPO / "tests").rglob("*.py")]
    return "\n".join(p.read_text(encoding="utf-8") for p in paths if p.name != "test_slim_qt.py")
