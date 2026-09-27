"""PTY executor: output, exit codes, stderr, streaming, stop escalation, terminal handoff."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from somaari_ai import executor
from somaari_ai.executor import (
    CommandRunner,
    ExecResult,
    ExecutorError,
    Stream,
    handoff_reason,
    launch_in_terminal,
    resolve_shell,
    terminal_argv,
)
from somaari_ai.session import Session

PY = sys.executable


@pytest.fixture
def session(isolated_home):
    return Session.create(cwd=isolated_home)


def run(command, session, stop_after=None, grace=0.3):
    runner = CommandRunner(command, session.cwd, session.env, stop_grace_s=grace)
    events: list[tuple[float, Stream, str]] = []
    if stop_after is not None:
        threading.Timer(stop_after, runner.stop).start()
    result = runner.run(lambda text, stream: events.append((time.monotonic(), stream, text)))
    return result, events


def joined(events, stream=None):
    return "".join(text for _, s, text in events if stream is None or s is stream)


def pid_gone(pid, within=2.0):
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


def write_script(path: Path, body: str) -> Path:
    path.write_text(body)
    return path


# --- running --------------------------------------------------------------------------------


def test_echo_and_exit_zero(session):
    result, events = run("echo hello", session)
    assert joined(events) == "hello\n"  # ONLCR off: no \r\n from the PTY
    assert result.returncode == 0 and not result.stopped and result.signal_name is None
    assert result.duration_s < 5


def test_runs_in_session_cwd(session, isolated_home):
    (isolated_home / "sub").mkdir()
    session.change_dir(isolated_home / "sub")
    _, events = run("pwd; /bin/pwd", session)
    assert joined(events) == f"{isolated_home / 'sub'}\n" * 2


@pytest.mark.parametrize("code", [1, 3, 42])
def test_exit_codes(session, code):
    assert run(f"exit {code}", session)[0].returncode == code


def test_stderr_is_a_separate_stream(session):
    _, events = run("echo out; echo err >&2", session)
    assert joined(events, Stream.STDOUT) == "out\n"
    assert joined(events, Stream.STDERR) == "err\n"


def test_session_env_is_used(session):
    session.env["SOMAARI_TEST"] = "from session"
    _, events = run('echo "$SOMAARI_TEST"', session)
    assert joined(events) == "from session\n"


def test_output_is_a_tty(session):
    _, events = run("test -t 0 && test -t 1 && test -t 2 && echo tty", session)
    assert joined(events) == "tty\n"


def test_streams_incrementally_in_order(session, tmp_path):
    script = write_script(
        tmp_path / "s.py",
        "import sys, time\n"
        "print('a', flush=True); time.sleep(0.2)\n"
        "print('b', file=sys.stderr, flush=True); time.sleep(0.2)\n"
        "print('c', flush=True); time.sleep(0.2)\n",
    )
    started = time.monotonic()
    result, events = run(f"{PY} {script}", session)
    ended = started + result.duration_s
    assert [(s, t) for _, s, t in events] == [
        (Stream.STDOUT, "a\n"),
        (Stream.STDERR, "b\n"),
        (Stream.STDOUT, "c\n"),
    ]
    assert events[0][0] < ended - 0.3  # first line arrived long before the end


def test_utf8_split_across_writes(session):
    _, events = run(r"printf '\303'; sleep 0.1; printf '\251\n'", session)
    assert joined(events) == "é\n"


def test_big_output_is_complete(session):
    _, events = run("seq 1 20000", session)
    lines = joined(events).splitlines()
    assert lines[0] == "1" and lines[-1] == "20000" and len(lines) == 20000


def test_missing_shell_and_cwd(session, tmp_path):
    with pytest.raises(ExecutorError, match="shell not found"):
        # shell= is the program path, not subprocess's shell=True
        runner = CommandRunner("true", session.cwd, session.env, shell="/no/shell")  # noqa: S604
        runner.run(lambda *_: None)
    with pytest.raises(ExecutorError, match="working directory does not exist"):
        CommandRunner("true", tmp_path / "gone", session.env).run(lambda *_: None)


def test_resolve_shell_uses_path():
    assert resolve_shell("bash").endswith("/bash")


def test_leftover_background_job_is_hung_up(session):
    result, events = run("sleep 30 & echo $!", session)
    assert result.returncode == 0
    assert pid_gone(int(joined(events).strip()))


def test_footer_format():
    assert ExecResult(0, None, 0.1234, False).footer() == "[exit 0 · 0.12s]"
    assert ExecResult(130, "SIGINT", 1.5, True).footer() == "[stopped · exit 130 · SIGINT · 1.50s]"


# --- stop -----------------------------------------------------------------------------------


def test_stop_kills_sleep(session):
    started = time.monotonic()
    result, _ = run("sleep 30", session, stop_after=0.3)
    assert time.monotonic() - started < 2
    assert result.stopped
    assert result.signal_name == "SIGINT" and result.returncode == 130


def test_stop_before_run_still_stops(session):
    runner = CommandRunner("sleep 30", session.cwd, session.env, stop_grace_s=0.3)
    runner.stop()
    started = time.monotonic()
    assert runner.run(lambda *_: None).stopped
    assert time.monotonic() - started < 2


def test_stop_after_run_is_harmless(session):
    runner = CommandRunner("true", session.cwd, session.env)
    runner.run(lambda *_: None)
    runner.stop()  # wake pipe already closed: must not write to a reused fd


def test_stop_kills_grandchildren(session, tmp_path):
    pidfile = tmp_path / "pid"
    script = write_script(
        tmp_path / "loop.py",
        "import os, sys, time\n"
        f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        "while True: time.sleep(0.05)\n",
    )
    runner = CommandRunner(
        f"bash -c '{PY} {script}; echo never'", session.cwd, session.env, stop_grace_s=0.3
    )

    def stop_when_started():
        deadline = time.monotonic() + 5
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.1)
        runner.stop()

    threading.Thread(target=stop_when_started).start()
    events = []
    result = runner.run(lambda text, stream: events.append(text))
    assert result.stopped
    assert "never" not in "".join(events)
    assert pid_gone(int(pidfile.read_text()))


def test_stop_escalates_to_sigterm(session, tmp_path):
    script = write_script(
        tmp_path / "noint.py",
        "import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "print('ready', flush=True)\ntime.sleep(30)\n",
    )
    started = time.monotonic()
    result, _ = run(f"exec {PY} {script}", session, stop_after=0.5, grace=0.3)
    assert result.signal_name == "SIGTERM"
    assert time.monotonic() - started < 3


def test_stop_escalates_to_sigkill(session):
    started = time.monotonic()
    result, _ = run("trap '' INT TERM; sleep 30", session, stop_after=0.3, grace=0.3)
    assert result.signal_name == "SIGKILL" and result.returncode == 137
    assert time.monotonic() - started < 3


# --- handoff --------------------------------------------------------------------------------

PROGRAMS = ["top", "htop", "vim", "less", "man", "ssh", "watch"]
BARE = ["python", "python3", "bash", "zsh"]


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("htop", "htop"),
        ("htop -d 10", "htop"),
        ("/usr/bin/vim notes.txt", "vim"),
        ("FOO=1 less file", "less"),
        ("ps aux | less", "less"),
        ("make && man make", "man"),
        ("watch -n1 date", "watch"),
        ("python3", "python3"),
        ("python3 script.py", None),
        ("python3 -c 'print(1)'", None),
        ("bash", "bash"),
        ("bash -c 'echo hi'", None),
        ("sudo apt update", "sudo"),
        ("cd /tmp && sudo ls", "sudo"),
        ("echo sudo htop", None),
        ("ls -la", None),
        ("grep 'less' file", None),
        ("echo 'unterminated", None),
        ("", None),
    ],
)
def test_handoff_reason(command, reason):
    assert handoff_reason(command, PROGRAMS, BARE) == reason


def test_terminal_argv_xfce():
    argv = terminal_argv("/usr/bin/xfce4-terminal", "/bin/bash", "htop", Path("/w"), hold=False)
    assert argv == [
        "/usr/bin/xfce4-terminal",
        "--working-directory",
        "/w",
        "-x",
        "/bin/bash",
        "-c",
        "htop",
    ]
    held = terminal_argv("/usr/bin/xfce4-terminal", "/bin/bash", "sudo ls", Path("/w"), hold=True)
    assert "--hold" in held


def test_terminal_argv_generic():
    argv = terminal_argv("/usr/bin/xterm", "/bin/bash", "htop", Path("/w"), hold=False)
    assert argv == ["/usr/bin/xterm", "-e", "/bin/bash", "-c", "htop"]


def test_launch_in_terminal_uses_popen(monkeypatch, session):
    calls = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            calls.append((argv, kwargs))

        def poll(self):
            return 0

    monkeypatch.setattr(executor.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(executor.subprocess, "Popen", FakePopen)
    launch_in_terminal("htop", session.cwd, session.env, "xfce4-terminal", "/bin/bash")
    argv, kwargs = calls[0]
    assert argv[0] == "/usr/bin/xfce4-terminal"
    assert argv[-3:] == ["/bin/bash", "-c", "htop"]
    assert kwargs["cwd"] == session.cwd
    assert kwargs["start_new_session"] is True
    assert "shell" not in kwargs


def test_launch_in_terminal_missing(monkeypatch, session):
    monkeypatch.setattr(executor.shutil, "which", lambda name: None)
    with pytest.raises(ExecutorError, match="terminal not found: nope-term"):
        launch_in_terminal("htop", session.cwd, session.env, "nope-term", "/bin/bash")
