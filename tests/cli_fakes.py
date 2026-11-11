"""A scripted line source and a ready-made Cli for tests (no terminal, no readline)."""

from __future__ import annotations

import io

from somaari_terminal.cli import Cli
from somaari_terminal.config import AppConfig


class FakeReader:
    """Hands out scripted lines; EOFError (Ctrl+D) when they run out."""

    def __init__(self, *lines):
        self.lines = list(lines)
        self.prompts: list[str] = []
        self.prefills: list[str] = []
        self.asked: list[str] = []
        self.history: list[str] = []

    def _next(self):
        if not self.lines:
            raise EOFError
        item = self.lines.pop(0)
        if isinstance(item, BaseException) or (
            isinstance(item, type) and issubclass(item, BaseException)
        ):
            raise item
        return item

    def read(self, prompt, prefill=""):
        self.prompts.append(prompt)
        self.prefills.append(prefill)
        return self._next()

    def ask(self, prompt):
        self.asked.append(prompt)
        return self._next()

    def set_history(self, entries):
        self.history = list(entries)

    def add_history(self, line):
        self.history.append(line)


class TtyOut(io.StringIO):
    def isatty(self):
        return True


def make_cli(*lines, cfg=None, env=None, tty=False, **kwargs) -> Cli:
    """A Cli over scripted input, writing to a StringIO (`cli.out.getvalue()`)."""
    cfg = cfg or AppConfig.model_validate({"terminal": {"stop_grace_s": 0.3}})
    out = TtyOut() if tty else io.StringIO()
    return Cli(
        cfg, reader=FakeReader(*lines), out=out, env=env if env is not None else {}, **kwargs
    )


def run_cli(*lines, **kwargs) -> tuple[Cli, str]:
    cli = make_cli(*lines, **kwargs)
    assert cli.run() == 0
    return cli, cli.out.getvalue()
