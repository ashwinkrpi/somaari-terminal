"""Shared fixtures. Every test runs with HOME and XDG dirs pointed at tmp_path."""

from __future__ import annotations

import logging
import os
import shlex

import pytest

from somaari_terminal import config, executor, openers
from somaari_terminal.ai import (
    anthropic_client,
    decision_log,
    jev_client,
    ollama_client,
    openrouter_client,
)
from somaari_terminal.session import PRIVATE_ENV_KEYS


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
    logger = logging.getLogger("somaari_terminal")
    for h in list(logger.handlers):
        if getattr(h, "_somaari_terminal", False):
            logger.removeHandler(h)
            h.close()


@pytest.fixture
def user_config_file(isolated_home):
    path = isolated_home / ".config" / "somaari-terminal" / "config.yaml"
    path.parent.mkdir(parents=True)
    return path


@pytest.fixture(autouse=True)
def launches(monkeypatch):
    """No test ever starts a real browser, app, file opener or terminal: launches are recorded."""
    calls: list[tuple[list[str], object]] = []
    monkeypatch.setattr(
        openers, "spawn_detached", lambda argv, cwd, env: calls.append((list(argv), cwd))
    )
    return calls


PRIVILEGED = frozenset({"sudo", "doas", "pkexec", "su"})


@pytest.fixture(autouse=True)
def no_privileged_commands(monkeypatch):
    """No test ever runs sudo/doas/pkexec/su for real (passwordless sudo is common on a Pi).

    sudo runs in the PTY view since 2026-10-04; GUI tests record start_command instead.
    """
    real_run = executor.CommandRunner.run

    def guarded(self, *args, **kwargs):
        try:
            words = shlex.split(self.command.replace(";", " ; ").replace("|", " | "))
        except ValueError:
            words = self.command.split()
        if PRIVILEGED & {os.path.basename(w.strip("()&")) for w in words}:
            raise AssertionError(f"test tried to run a privileged command: {self.command}")
        return real_run(self, *args, **kwargs)

    monkeypatch.setattr(executor.CommandRunner, "run", guarded)


@pytest.fixture(autouse=True)
def no_live_ai(monkeypatch):
    """No test ever calls a real AI service: keys are removed and no live client can be built.

    Tests that exercise JevClient or a generator provider pass an httpx2 MockTransport
    (see test_jev_client.py, test_openrouter_client.py, …).
    """
    for key in PRIVATE_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    real_build = jev_client.JevClient._sdk_client

    def guarded(self):
        if self._transport is None:
            raise AssertionError("test tried to build a live TypeSafe client")
        return real_build(self)

    monkeypatch.setattr(jev_client.JevClient, "_sdk_client", guarded)

    for cls, method in (
        (openrouter_client.OpenRouterClient, "_http"),
        (anthropic_client.AnthropicClient, "_http"),
        (ollama_client.OllamaClient, "_http"),
    ):
        real = getattr(cls, method)

        def guarded_provider(self, _real=real, _cls=cls):
            if self._transport is None:
                raise AssertionError(f"test tried to build a live {_cls.__name__}")
            return _real(self)

        monkeypatch.setattr(cls, method, guarded_provider)
    yield
    decision_log.close_decision_log()
