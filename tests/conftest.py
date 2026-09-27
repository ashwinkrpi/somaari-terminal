"""Shared fixtures. Every test runs with HOME and XDG dirs pointed at tmp_path."""

from __future__ import annotations

import logging

import pytest

from somaari_ai import config


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    config.get_config.cache_clear()
    yield home
    config.get_config.cache_clear()
    logger = logging.getLogger("somaari_ai")
    for h in list(logger.handlers):
        if getattr(h, "_somaari_ai", False):
            logger.removeHandler(h)
            h.close()


@pytest.fixture
def user_config_file(isolated_home):
    path = isolated_home / ".config" / "somaari-ai" / "config.yaml"
    path.parent.mkdir(parents=True)
    return path
