"""Fixtures for the Part E acceptance tests (the harness is in accept_helpers.py)."""

from __future__ import annotations

import shutil

import pytest
from accept_helpers import INSTALLED, make_term
from jev_fakes import TEST_KEY

from somaari_terminal.gui.main_window import RunState


@pytest.fixture
def installed(monkeypatch):
    """Pretend exactly these programs are installed (plus the real PATH for anything else)."""
    names = set(INSTALLED)
    real_which = shutil.which

    def which(name, *args, **kwargs):
        if name in names:
            return f"/usr/bin/{name}"
        if name in {"firefox", "htop"}:  # decided by `names` only, whatever this machine has
            return None
        return real_which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", which)
    return names


@pytest.fixture
def term(qtbot, isolated_home, monkeypatch, launches, installed):
    """A window in ~ with a Jev key set, a fake Jev and a working fake generator."""
    monkeypatch.chdir(isolated_home)
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    t = make_term(qtbot, monkeypatch, launches, installed)
    yield t
    if t.win.confirm_dialog is not None:
        t.win.confirm_dialog.reject()
    if t.win.run_state is not RunState.IDLE:
        t.win.stop_requested.emit()
        qtbot.waitUntil(lambda: t.win.run_state is RunState.IDLE, timeout=3000)


@pytest.fixture
def term_for(qtbot, isolated_home, monkeypatch, launches, installed):
    """term_for(cfg): like `term`, with a config of the test's own."""
    monkeypatch.chdir(isolated_home)
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    return lambda cfg: make_term(qtbot, monkeypatch, launches, installed, cfg)
