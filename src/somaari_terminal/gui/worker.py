"""Background jobs: run a callable on a QThreadPool and stream its output back via Qt signals.

The job function receives a JobContext and runs off the GUI thread, so it must never touch
widgets. Signals emitted from the pool thread are queued and delivered on the GUI thread.
Cancellation is cooperative: jobs poll `ctx.cancelled` or wait with `ctx.sleep()`; jobs that
block elsewhere pass `on_cancel` (e.g. CommandRunner.stop).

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

from somaari_terminal.gui.terminal_view import OutputKind
from somaari_terminal.redact import redact_text

log = logging.getLogger(__name__)


class WorkerSignals(QObject):
    output = Signal(str, str)  # text, OutputKind value
    secret = Signal(bool)  # the command started/stopped reading a password (input is masked)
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

    def set_secret(self, reading: bool) -> None:
        self._signals.secret.emit(reading)

    def sleep(self, seconds: float) -> bool:
        """Wait up to `seconds`. Returns False (early) if the job was cancelled."""
        return not self._cancel.wait(seconds)


JobFn = Callable[[JobContext], Any]


class Worker(QRunnable):
    def __init__(self, fn: JobFn, name: str = "job", on_cancel: Callable[[], None] | None = None):
        super().__init__()
        self.setAutoDelete(False)  # lifetime is owned by WorkerPool / Python references
        self.name = name
        self.signals = WorkerSignals()
        self._fn: JobFn | None = fn
        self._cancel = threading.Event()
        self._on_cancel = on_cancel  # for jobs that block in something other than ctx.sleep()

    def cancel(self) -> None:
        self._cancel.set()
        if self._on_cancel is not None:
            self._on_cancel()

    @property
    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    def release(self) -> None:
        """After `done` was delivered: drop the job and its signal connections.

        Slots are usually lambdas that capture this worker, and PySide keeps them alive from
        the C++ side where Python's GC can't see the cycle, so without this every finished
        worker (and whatever its job captured) stayed in memory for the whole session.
        """
        self._fn = None
        self._on_cancel = None
        self.signals.deleteLater()  # its connections, and the lambdas they hold, go with it

    def run(self) -> None:
        try:
            if self._fn is None:
                raise RuntimeError(f"worker {self.name} was already run")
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
        # Connected last, so it runs after the caller's own `done` slots.
        worker.signals.done.connect(lambda: self._finished(worker))
        # The bound method, not the QRunnable: PySide's start(runnable) keeps a reference to
        # every runnable for the pool's lifetime; start(callable) lets it go after the run.
        self._pool.start(worker.run)
        return worker

    def _finished(self, worker: Worker) -> None:
        self._active.discard(worker)
        worker.release()

    def cancel_all(self) -> None:
        for worker in list(self._active):
            worker.cancel()

    def shutdown(self, timeout_ms: int) -> bool:
        """Cancel everything and wait up to timeout_ms. True if all jobs ended in time."""
        self.cancel_all()
        return self._pool.waitForDone(timeout_ms)
