"""Opt-in timings for `--profile`: startup phases and per-input steps, plus RSS. No GUI imports.

Off by default and near-free when off (every hook returns early). When on, lines go to stderr
and to the app log through the `somaari_terminal.profile` logger; both formatters redact. Lines hold
only phase/step names, route labels and numbers, never what was typed.

Startup times are measured from process start (Linux /proc), so they include the Python
interpreter and imports; elsewhere they fall back to the time this module was imported.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import TextIO

from somaari_terminal.redact import redact_text

LOGGER_NAME = "somaari_terminal.profile"

log = logging.getLogger(LOGGER_NAME)
_imported_at = time.perf_counter()
_origin: float | None = None  # perf_counter() value that corresponds to process start
_enabled = False
_serial = 0


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return "profile: " + redact_text(record.getMessage())


def process_age_s() -> float | None:
    """Seconds since this process started, from /proc (clock-tick resolution). None elsewhere."""
    try:
        with open("/proc/self/stat", encoding="ascii") as f:
            stat = f.read()
        with open("/proc/uptime", encoding="ascii") as f:
            uptime = float(f.read().split()[0])
        # Field 22 (starttime); split after the ")" that ends the command name.
        start_ticks = int(stat.rpartition(")")[2].split()[19])
        return max(0.0, uptime - start_ticks / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return None


def rss_mb() -> float | None:
    """Resident set size of this process in MiB (Linux /proc). None elsewhere."""
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def enable(stream: TextIO | None = None) -> None:
    """Turn profiling on for this process and print to `stream` (stderr by default)."""
    global _enabled, _origin
    if _enabled:
        return
    age = process_age_s()
    now = time.perf_counter()
    _origin = now - age if age is not None else _imported_at
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(_RedactingFormatter())
    handler._somaari_terminal = True  # type: ignore[attr-defined]
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    _enabled = True


def disable() -> None:
    """Back to the default (off); removes the stderr handler. For tests."""
    global _enabled, _origin, _serial
    for h in list(log.handlers):
        if getattr(h, "_somaari_terminal", False):
            log.removeHandler(h)
            h.close()
    log.setLevel(logging.NOTSET)
    _enabled, _origin, _serial = False, None, 0


def enabled() -> bool:
    return _enabled


def _fmt_rss() -> str:
    rss = rss_mb()
    return f" · rss {rss:.0f} MB" if rss is not None else ""


def phase(name: str, rss: bool = False) -> None:
    """One startup phase: `startup <name> <ms since process start> (cpu <ms used so far>)`."""
    if not _enabled or _origin is None:
        return
    ms = (time.perf_counter() - _origin) * 1000
    cpu = time.process_time() * 1000  # all threads; the gap to `ms` is time spent waiting
    log.info("startup %s %.1f ms (cpu %.0f)%s", name, ms, cpu, _fmt_rss() if rss else "")


class InputTimer:
    """Times one submitted line: named steps (ms since submit), then one summary line."""

    def __init__(self, serial: int):
        self.serial = serial
        self._t0 = time.perf_counter()
        self._steps: list[tuple[str, float]] = []
        self.finished = False

    def step(self, name: str) -> None:
        """Record `name` once (the first time it happens, e.g. the first output chunk)."""
        if self.finished or any(n == name for n, _ in self._steps):
            return
        self._steps.append((name, (time.perf_counter() - self._t0) * 1000))

    def finish(self, route: str) -> str:
        """Log and return the summary line; later calls do nothing and return ""."""
        if self.finished:
            return ""
        self.finished = True
        total = (time.perf_counter() - self._t0) * 1000
        steps = "".join(f" · {name} {ms:.1f}" for name, ms in self._steps)
        line = f"input #{self.serial} {route}:{steps} · done {total:.1f} ms{_fmt_rss()}"
        log.info("%s", line)
        return line


def start_input() -> InputTimer | None:
    """A timer for a newly submitted line, or None when profiling is off."""
    global _serial
    if not _enabled:
        return None
    _serial += 1
    return InputTimer(_serial)
