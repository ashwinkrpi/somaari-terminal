"""Worker pool: output streaming, results, failures, cancellation."""

from __future__ import annotations

import threading

import pytest

from somaari_ai.gui.terminal_view import OutputKind
from somaari_ai.gui.worker import Worker, WorkerPool


@pytest.fixture
def pool(qtbot):
    p = WorkerPool()
    yield p
    p.shutdown(2000)


def collect(worker):
    events = []
    worker.signals.output.connect(lambda text, kind: events.append(("out", text, kind)))
    worker.signals.finished.connect(lambda r: events.append(("finished", r)))
    worker.signals.cancelled.connect(lambda: events.append(("cancelled",)))
    worker.signals.failed.connect(lambda m: events.append(("failed", m)))
    worker.signals.done.connect(lambda: events.append(("done",)))
    return events


def test_streams_output_then_finishes(qtbot, pool):
    def job(ctx):
        ctx.emit("a")
        ctx.emit("b", OutputKind.STDERR)
        return 42

    worker = Worker(job)
    events = collect(worker)
    with qtbot.waitSignal(worker.signals.done, timeout=2000):
        pool.start(worker)
    assert events == [
        ("out", "a", "stdout"),
        ("out", "b", "stderr"),
        ("finished", 42),
        ("done",),
    ]
    assert pool.active_count == 0


def test_failure_is_reported_redacted(qtbot, pool):
    def job(ctx):
        raise RuntimeError("bad key sk-ant-abcdefghijklmnopqrstuvwxyz")

    worker = Worker(job)
    events = collect(worker)
    with qtbot.waitSignal(worker.signals.done, timeout=2000):
        pool.start(worker)
    assert events[0][0] == "failed"
    assert "sk-ant-" not in events[0][1]
    assert events[-1] == ("done",)


def sleepy_job(ctx, duration_s=10.0):
    if not ctx.sleep(duration_s):
        ctx.emit("job stopped", OutputKind.SYSTEM)
        return 0
    return 1


def test_cancel_stops_job_early(qtbot, pool):
    worker = Worker(sleepy_job)
    events = collect(worker)
    pool.start(worker)
    with qtbot.waitSignal(worker.signals.done, timeout=2000):
        pool.cancel_all()
    assert ("out", "job stopped", "system") in events
    assert ("cancelled",) in events
    assert not any(e[0] == "finished" for e in events)


def test_cancel_calls_on_cancel_hook(qtbot, pool):
    released = threading.Event()
    worker = Worker(lambda ctx: released.wait(5), on_cancel=released.set)
    pool.start(worker)
    with qtbot.waitSignal(worker.signals.done, timeout=2000):
        worker.cancel()
    assert released.is_set()


def test_shutdown_waits_for_jobs(qtbot):
    pool = WorkerPool()
    pool.start(Worker(sleepy_job))
    assert pool.shutdown(2000) is True
