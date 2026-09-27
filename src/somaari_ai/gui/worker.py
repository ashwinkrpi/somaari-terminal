"""Background jobs: run a callable on a QThreadPool and stream its output back via Qt signals.

The job function receives a JobContext and runs off the GUI thread, so it must never touch
widgets. Signals emitted from the pool thread are queued and delivered on the GUI thread.
Cancellation is cooperative: jobs poll `ctx.cancelled` or wait with `ctx.sleep()`.

Usage (connect before start, or early output can be missed):
    worker = Worker(fn, name="ls")
    worker.signals.output.connect(view.append)
    pool.start(worker)
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from somaari_ai.gui.terminal_view import OutputKind
from somaari_ai.redact import redact_text

log = logging.getLogger(__name__)


class WorkerSignals(QObject):
    output = Signal(str, str)  # text, OutputKind value
    finished = Signal(object)  # the job's return value (not emitted if cancelled or failed)
    cancelled = Signal()
    failed = Signal(str)  # redacted error message
    done = Signal()  # always last


class JobContext:
    def __init__(self, signals: WorkerSignals, cancel_event: threading.Event):
        self._signals = signals
        self._cancel = cancel_event

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def emit(self, text: str, kind: OutputKind = OutputKind.STDOUT) -> None:
        self._signals.output.emit(text, OutputKind(kind).value)

    def sleep(self, seconds: float) -> bool:
        """Wait up to `seconds`. Returns False (early) if the job was cancelled."""
        return not self._cancel.wait(seconds)


JobFn = Callable[[JobContext], Any]


class Worker(QRunnable):
    def __init__(self, fn: JobFn, name: str = "job"):
        super().__init__()
        self.setAutoDelete(False)  # lifetime is owned by WorkerPool / Python references
        self.name = name
        self.signals = WorkerSignals()
        self._fn = fn
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self) -> None:
        try:
            result = self._fn(JobContext(self.signals, self._cancel))
        except Exception as e:
            log.exception("job %s failed", self.name)
            self.signals.failed.emit(redact_text(str(e)) or type(e).__name__)
        else:
            if self._cancel.is_set():
                self.signals.cancelled.emit()
            else:
                self.signals.finished.emit(result)
        finally:
            self.signals.done.emit()


class WorkerPool(QObject):
    """Small private thread pool that keeps running workers alive until they report done."""

    def __init__(self, max_threads: int = 2, parent: QObject | None = None):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max_threads)
        self._active: set[Worker] = set()

    @property
    def active_count(self) -> int:
        return len(self._active)

    def start(self, worker: Worker) -> Worker:
        self._active.add(worker)
        worker.signals.done.connect(lambda: self._active.discard(worker))
        self._pool.start(worker)
        return worker

    def cancel_all(self) -> None:
        for worker in list(self._active):
            worker.cancel()

    def shutdown(self, timeout_ms: int) -> bool:
        """Cancel everything and wait up to timeout_ms. True if all jobs ended in time."""
        self.cancel_all()
        return self._pool.waitForDone(timeout_ms)


def demo_job(ctx: JobContext, duration_s: float = 3.0, lines: int = 6) -> int:
    """Stage 2 stand-in for a long command: streams `lines` lines over `duration_s` seconds."""
    step = duration_s / lines
    for i in range(1, lines + 1):
        if not ctx.sleep(step):
            ctx.emit("demo job stopped", OutputKind.SYSTEM)
            return i - 1
        ctx.emit(f"demo line {i}/{lines}")
    return lines
