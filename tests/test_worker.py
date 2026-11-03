"""Worker pool: output streaming, results, failures, cancellation."""

from __future__ import annotations

import sys
import threading

import pytest

from somaari_terminal.gui.terminal_view import OutputKind
from somaari_terminal.gui.worker import Worker, WorkerPool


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
    qtbot.waitUntil(lambda: pool.active_count == 0, timeout=2000)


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


def test_finished_workers_are_freed(qtbot, pool):
    """Neither the pool nor the lambdas connected to a worker keep it (and what its job
    captured) alive after `done`: that leaked every command's runner and turn (Stage 12)."""
    import gc
    import weakref

    from PySide6.QtCore import QCoreApplication, QEvent

    class Payload:  # stands in for what a job closure captures (runner, env, turn)
        pass

    payload = Payload()
    worker = Worker(lambda ctx, p=payload: 1)
    worker.signals.done.connect(lambda w=worker: w.name)  # captures the worker, as the app's do
    refs = weakref.ref(worker), weakref.ref(payload)
    with qtbot.waitSignal(worker.signals.done, timeout=2000):
        pool.start(worker)
    qtbot.waitUntil(lambda: pool.active_count == 0, timeout=2000)
    del worker, payload
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    gc.collect()
    assert refs[0]() is None and refs[1]() is None


def test_release_happens_after_the_callers_done_slots(qtbot, pool):
    worker = Worker(lambda ctx: 5)
    seen = []
    worker.signals.finished.connect(seen.append)
    worker.signals.done.connect(lambda: seen.append(worker._fn is not None))
    with qtbot.waitSignal(worker.signals.done, timeout=2000):
        pool.start(worker)
    assert seen == [5, True]
    # Cross-thread `done` is one queued event per slot: waitSignal can return before the
    # pool's release slot has run, so wait for it rather than asserting at once.
    qtbot.waitUntil(lambda: worker._fn is None, timeout=2000)


@pytest.mark.skipif(sys.version_info >= (3, 12), reason="None is immortal from Python 3.12")
def test_pool_does_not_leak_none_references(qtbot, pool):
    # PySide6 6.8.1+ drops a reference to None per start(); on 3.11 that ends in a
    # "deallocating None" abort. Fails if the 6.8.0.x pin in pyproject.toml is loosened.
    def run_batch():
        workers = [pool.start(Worker(lambda ctx: None)) for _ in range(50)]
        qtbot.waitUntil(lambda: pool.active_count == 0, timeout=5000)
        return workers

    run_batch()  # warm up caches that legitimately hold None
    before = sys.getrefcount(None)
    run_batch()
    assert sys.getrefcount(None) - before > -25
