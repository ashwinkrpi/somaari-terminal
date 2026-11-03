#!/usr/bin/env python3
"""Stage 12 measurements on the Pi: startup, routing, idle CPU, leftover processes and RSS.

Every run uses throwaway XDG config/data dirs, so your settings, history and logs are never
touched (the defaults from config/default.yaml apply). API keys still load from .env the way
the app loads them; only `ai` makes network calls, and it never runs what the AI proposes
(confirmations are declined).

    .venv/bin/python scripts/perf_bench.py startup [--runs 10] [--offscreen]
    .venv/bin/python scripts/perf_bench.py detector
    .venv/bin/python scripts/perf_bench.py inputs [--rounds 5]
    .venv/bin/python scripts/perf_bench.py idle [--seconds 60] [--offscreen]
    .venv/bin/python scripts/perf_bench.py children
    .venv/bin/python scripts/perf_bench.py ai            # live Jev/OpenRouter/Claude calls

`startup` and `idle` launch the real app (`python -m somaari_terminal --profile`); without
--offscreen they show a window on DISPLAY (:0 by default) for a moment. "Cold" start drops
this app's files (venv, source, Python stdlib) from the page cache first with
posix_fadvise(DONTNEED) — no root needed, but pages other processes have mapped stay cached,
so it is a lower bound on a true first launch after boot.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIRST_FRAME = "first frame"
STARTUP_LINE = re.compile(r"profile: startup (.+?) ([\d.]+) ms \(cpu (\d+)\)(?: · rss (\d+) MB)?")
INPUT_LINE = re.compile(r"input #\d+ (?P<route>\S+):(?P<steps>.*) · done (?P<total>[\d.]+) ms")

# Twenty lines a session might see: builtins, shell (small and large output), detector paths.
COMMANDS = [
    "pwd",
    "echo hello",
    "ls -la /usr/bin",
    "cd /tmp",
    "cd -",
    "date",
    "uname -a",
    "seq 1 20000",
    "true",
    "false",
    "export PERF_BENCH=1",
    "printenv | wc -l",
    "cat /proc/cpuinfo",
    "help",
    "ls",
    "df -h",
    "free -m",
    "echo $HOME",
    "sleep 0.2",
    "history",
]
DETECTOR_INPUTS = [
    "ls -lah",
    "pwd",
    "git status",
    'find . -name "*.py"',
    "find Raspberry Pi Python tutorials",
    "show me the files here",
    "open Downloads",
    "open ~/Documents/report.pdf",
    "https://github.com",
    "open github.com",
    "search Raspberry Pi 5 projects",
    "open Firefox",
    "open VS Code",
    "run docker ps",
    "what is using my RAM?",
    "htop",
    "rm -rf /",
    "summarize this text: the quick brown fox",
]
AI_INPUTS = [
    "show me the files here",
    "what is using my RAM?",
    "In one sentence: what is a pseudo-terminal?",
    "show CPU usage",
]
MARKER = "3000.4242"  # unique sleep length: finds our test processes in /proc


def isolated_env(tmp: Path, offscreen: bool) -> dict[str, str]:
    env = dict(os.environ)
    env["XDG_CONFIG_HOME"] = str(tmp / "config")
    env["XDG_DATA_HOME"] = str(tmp / "data")
    if offscreen:
        env["QT_QPA_PLATFORM"] = "offscreen"
    elif not env.get("DISPLAY"):
        env["DISPLAY"] = ":0"
    return env


def stats(values: list[float]) -> str:
    if not values:
        return "n/a"
    return (
        f"median {statistics.median(values):7.1f}  min {min(values):7.1f}  max {max(values):7.1f}"
    )


# --- startup -----------------------------------------------------------------------------------


def evict_page_cache() -> int:
    """Drop this app's files from the page cache (best effort, no root). Returns files touched."""
    roots = [Path(sys.prefix), REPO / "src", Path(sysconfig.get_paths()["stdlib"])]
    count = 0
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                try:
                    fd = os.open(os.path.join(dirpath, name), os.O_RDONLY)
                except OSError:
                    continue
                try:
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                    count += 1
                except OSError:
                    pass
                finally:
                    os.close(fd)
    return count


def launch_once(env: dict[str, str], timeout: float = 30.0) -> tuple[dict[str, float], float]:
    """Start the app with --profile, read phases until the first frame, then quit it."""
    proc = subprocess.Popen(  # noqa: S603 — our own interpreter and module
        [sys.executable, "-m", "somaari_terminal", "--profile"],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    phases: dict[str, float] = {}
    rss = 0.0
    deadline = time.monotonic() + timeout
    try:
        for line in proc.stderr or ():
            m = STARTUP_LINE.match(line)
            if m:
                phases[m.group(1)] = float(m.group(2))
                phases[f"{m.group(1)} [cpu]"] = float(m.group(3))
                if m.group(4):
                    rss = float(m.group(4))
                if m.group(1).startswith(FIRST_FRAME):
                    break
            if time.monotonic() > deadline:
                break
    finally:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    return phases, rss


def cmd_startup(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        env = isolated_env(Path(tmp), args.offscreen)
        where = "offscreen" if args.offscreen else f"DISPLAY={env['DISPLAY']}"
        print(f"startup: {args.runs} cold + {args.runs} warm runs ({where})")
        launch_once(env)  # creates the throwaway dirs, so the first run isn't special
        for mode in ("cold", "warm"):
            runs: list[dict[str, float]] = []
            rss: list[float] = []
            for _ in range(args.runs):
                if mode == "cold":
                    evict_page_cache()
                    time.sleep(0.5)
                phases, r = launch_once(env)
                runs.append(phases)
                rss.append(r)
            print(f"\n{mode} (ms since process start)")
            names = list(dict.fromkeys(n for p in runs for n in p))
            for name in names:
                print(f"  {name:22} {stats([p[name] for p in runs if name in p])}")
            print(f"  {'rss at first frame MB':22} {stats(rss)}")
    return 0


# --- in-process helpers --------------------------------------------------------------------------


def isolate_this_process(tmp: Path) -> None:
    os.environ["XDG_CONFIG_HOME"] = str(tmp / "config")
    os.environ["XDG_DATA_HOME"] = str(tmp / "data")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def rss_mb() -> float:
    from somaari_terminal.profiling import rss_mb as current

    return current() or 0.0


def make_window(tmp: Path, keys: bool = False):
    """An offscreen MainWindow with --profile timings collected in memory. Without `keys` no
    API key is loaded, so anything the detector can't place stops at "AI unavailable"."""
    import io

    from PySide6.QtWidgets import QApplication

    from somaari_terminal import profiling
    from somaari_terminal.config import get_config
    from somaari_terminal.envfile import load_api_keys
    from somaari_terminal.gui.main_window import MainWindow
    from somaari_terminal.session import PRIVATE_ENV_KEYS

    buf = io.StringIO()
    profiling.enable(buf)
    if keys:
        load_api_keys()
    else:
        for name in PRIVATE_ENV_KEYS:
            os.environ.pop(name, None)
    app = QApplication.instance() or QApplication([sys.argv[0]])
    window = MainWindow(get_config())
    window.show()
    wait_idle(app, window)
    work = tmp / "work"
    work.mkdir(exist_ok=True)
    submit(app, window, f"cd {work}")
    return app, window, buf


def wait_idle(app, window, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if window.confirm_dialog is not None:
            window.confirm_dialog.reject()  # the bench never approves anything
            continue
        if window._job is None and window.pool.active_count == 0:
            app.processEvents()
            return
        time.sleep(0.005)
    raise TimeoutError("window did not go idle")


def submit(app, window, text: str) -> None:
    window.input.setText(text)
    window.input.submit()
    wait_idle(app, window)


def timing_lines(buf) -> list[re.Match]:
    return [m for m in map(INPUT_LINE.search, buf.getvalue().splitlines()) if m]


def print_timings(buf) -> None:
    by_route: dict[str, list[re.Match]] = {}
    for m in timing_lines(buf):
        by_route.setdefault(m.group("route"), []).append(m)
    print("per-input timings (ms since Enter)")
    for route, matches in sorted(by_route.items()):
        print(
            f"  {route:22} n={len(matches):3}  done: {stats([float(m['total']) for m in matches])}"
        )
        steps: dict[str, list[float]] = {}
        for m in matches:
            for part in m.group("steps").split(" · "):
                name, _, ms = part.strip().rpartition(" ")
                if name:
                    steps.setdefault(name, []).append(float(ms))
        for name, values in steps.items():
            print(f"      {name:18} {stats(values)}")


# --- detector ------------------------------------------------------------------------------------


def cmd_detector(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        isolate_this_process(Path(tmp))
        from somaari_terminal import openers, router, security
        from somaari_terminal.config import get_config
        from somaari_terminal.detector import DetectContext
        from somaari_terminal.session import Session

        cfg = get_config()
        session = Session.create()
        apps = openers.AppRegistry.from_config(cfg.applications)
        ctx = DetectContext.create(session.cwd, session.env, cfg, apps)
        t = time.perf_counter()
        apps.warm()
        print(
            f"app index warm-up (worker pool at startup): {(time.perf_counter() - t) * 1000:.1f} ms"
        )
        t = time.perf_counter()
        security.warm()
        ms = (time.perf_counter() - t) * 1000
        print(f"bash parser warm-up (worker pool at startup): {ms:.1f} ms")
        worst: list[tuple[float, str]] = []
        for text in DETECTOR_INPUTS:
            t = time.perf_counter()
            router.route_local(text, session, [], ctx)
            first = (time.perf_counter() - t) * 1000
            samples = []
            for _ in range(args.repeat):
                t = time.perf_counter()
                router.route_local(text, session, [], ctx)
                samples.append((time.perf_counter() - t) * 1000)
            worst.append((max(first, *samples), text))
            print(
                f"  {text[:36]:36} first {first:6.2f}  median {statistics.median(samples):6.2f}"
                f"  max {max(samples):6.2f} ms"
            )
        sctx = security.SecurityContext.create(session.cwd, session.env, cfg.security)
        samples = []
        for text in DETECTOR_INPUTS:
            t = time.perf_counter()
            security.validate(text, "user", sctx)
            samples.append((time.perf_counter() - t) * 1000)
        print(f"security.validate over the same inputs: {stats(samples)} ms")
        print(f"slowest route_local: {max(worst)[0]:.2f} ms ({max(worst)[1]!r}) — target < 100 ms")
    return 0


# --- inputs + RSS --------------------------------------------------------------------------------


def cmd_inputs(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        isolate_this_process(Path(tmp))
        app, window, buf = make_window(Path(tmp))
        print(f"RSS idle after startup: {rss_mb():.0f} MB")
        for round_no in range(1, args.rounds + 1):
            for command in COMMANDS:
                submit(app, window, command)
            blocks = window.output.document().blockCount()
            print(
                f"RSS after {round_no * len(COMMANDS):3} commands: {rss_mb():.0f} MB"
                f"  (scrollback blocks {blocks}, recall {len(window.input.history)},"
                f" turns {len(window.turns)})"
            )
        print()
        print_timings(buf)
        window.close()
    return 0


# --- idle CPU ------------------------------------------------------------------------------------


def cpu_ticks(pid: int) -> int:
    with open(f"/proc/{pid}/stat", encoding="ascii") as f:
        fields = f.read().rpartition(")")[2].split()
    return int(fields[11]) + int(fields[12])  # utime + stime


def cmd_idle(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        env = isolated_env(Path(tmp), args.offscreen)
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "somaari_terminal", "--profile"],
            cwd=REPO,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            for line in proc.stderr or ():
                if FIRST_FRAME in line:
                    break
            time.sleep(3)  # let the startup warm-ups on the worker pool finish
            hz = os.sysconf("SC_CLK_TCK")
            before, t0 = cpu_ticks(proc.pid), time.monotonic()
            time.sleep(args.seconds)
            used = (cpu_ticks(proc.pid) - before) / hz
            wall = time.monotonic() - t0
            threads = len(os.listdir(f"/proc/{proc.pid}/task"))
            print(
                f"idle CPU over {wall:.0f} s: {used:.2f} s CPU"
                f" = {100 * used / wall:.2f} % of one core ({threads} threads)"
            )
        finally:
            proc.send_signal(signal.SIGINT)
            proc.wait(10)
    return 0


# --- leftover processes --------------------------------------------------------------------------


def marked_processes() -> list[str]:
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
        except OSError:
            continue
        if MARKER in cmdline and "perf_bench" not in cmdline:
            found.append(f"{pid}: {cmdline.strip()}")
    return found


def cmd_children(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        isolate_this_process(Path(tmp))
        app, window, _buf = make_window(Path(tmp))
        for command in ["ls", "echo hi", f"sleep {MARKER} &", f"(sleep {MARKER} &); echo sub"]:
            submit(app, window, command)
        after_background = marked_processes()
        window.input.setText(f"sleep {MARKER}")
        window.input.submit()  # left running when the window closes
        deadline = time.monotonic() + 5
        while not marked_processes() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.05)
        running = marked_processes()
        t = time.perf_counter()
        window.close()
        close_ms = (time.perf_counter() - t) * 1000
        time.sleep(0.5)
        left = marked_processes()
        print(
            f"background jobs still alive after their command ended: {after_background or 'none'}"
        )
        print(f"running at close: {running or 'none'}")
        print(f"close took {close_ms:.0f} ms")
        print(f"left after close: {left or 'none'}")
        return 1 if left or after_background else 0


# --- live AI -------------------------------------------------------------------------------------


def cmd_ai(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        isolate_this_process(Path(tmp))
        app, window, buf = make_window(Path(tmp), keys=True)
        heavy = ("typesafe_sdk", "httpx2", "anthropic", "tenacity")

        def loaded() -> str:
            return ", ".join(m for m in heavy if m in sys.modules) or "none"

        print(f"RSS before AI: {rss_mb():.0f} MB · SDKs loaded: {loaded()}")
        for text in AI_INPUTS:
            submit(app, window, text)
            print(
                f"  after {text[:40]!r}: RSS {rss_mb():.0f} MB · generator "
                f"{window.generator_status} · SDKs loaded: {loaded()}"
            )
        print()
        print_timings(buf)
        window.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("startup")
    p.add_argument("--runs", type=int, default=10)
    p.add_argument("--offscreen", action="store_true")
    p = sub.add_parser("detector")
    p.add_argument("--repeat", type=int, default=50)
    p = sub.add_parser("inputs")
    p.add_argument("--rounds", type=int, default=5)
    p = sub.add_parser("idle")
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("--offscreen", action="store_true")
    sub.add_parser("children")
    sub.add_parser("ai")
    args = parser.parse_args()
    return {
        "startup": cmd_startup,
        "detector": cmd_detector,
        "inputs": cmd_inputs,
        "idle": cmd_idle,
        "children": cmd_children,
        "ai": cmd_ai,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
