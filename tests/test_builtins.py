"""Builtins: cd, pwd, export/unset, clear, history, exit, help; everything else falls through."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from somaari_terminal.builtins import Action, LineKind, run_builtin, split_words
from somaari_terminal.session import PRIVATE_ENV_KEYS, Session


@pytest.fixture
def session(isolated_home):
    (isolated_home / "proj" / "sub").mkdir(parents=True)
    (isolated_home / "file.txt").write_text("x")
    return Session.create(cwd=isolated_home, base_env={"HOME": str(isolated_home), "X": "1"})


def out(result):
    return [text for text, kind in result.lines if kind is LineKind.STDOUT]


def err(result):
    return [text for text, kind in result.lines if kind is LineKind.STDERR]


# --- cd -----------------------------------------------------------------------------------


def test_cd_relative_and_parent(session, isolated_home):
    res = run_builtin("cd proj/sub", session)
    assert res.cwd_changed and res.lines == []
    assert session.cwd == isolated_home / "proj" / "sub"
    run_builtin("cd ..", session)
    assert session.cwd == isolated_home / "proj"
    assert session.env["PWD"] == str(isolated_home / "proj")


def test_cd_no_arg_and_tilde_go_home(session, isolated_home):
    run_builtin("cd proj", session)
    run_builtin("cd", session)
    assert session.cwd == isolated_home
    run_builtin("cd ~/proj/sub", session)
    assert session.cwd == isolated_home / "proj" / "sub"
    run_builtin("cd ~", session)
    assert session.cwd == isolated_home


def test_cd_dash_returns_and_prints(session, isolated_home):
    assert err(run_builtin("cd -", session)) == ["cd: OLDPWD not set"]
    run_builtin("cd proj", session)
    res = run_builtin("cd -", session)
    assert session.cwd == isolated_home
    assert out(res) == [str(isolated_home)]
    assert session.env["OLDPWD"] == str(isolated_home / "proj")


def test_cd_absolute_quoted_and_var(session, isolated_home, tmp_path):
    spaced = tmp_path / "with space"
    spaced.mkdir()
    run_builtin(f'cd "{spaced}"', session)
    assert session.cwd == spaced
    session.env["TARGET"] = str(isolated_home / "proj")
    run_builtin("cd $TARGET/sub", session)
    assert session.cwd == isolated_home / "proj" / "sub"


def test_cd_glob(session, isolated_home):
    run_builtin("cd pro*", session)
    assert session.cwd == isolated_home / "proj"


def test_cd_keeps_symlink_path(session, isolated_home):
    (isolated_home / "link").symlink_to(isolated_home / "proj")
    run_builtin("cd link", session)
    assert session.cwd == isolated_home / "link"  # logical, like bash


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("cd nowhere", "cd: no such file or directory: nowhere"),
        ("cd file.txt", "cd: not a directory: file.txt"),
        ("cd a b", "cd: too many arguments"),
    ],
)
def test_cd_errors_leave_cwd(session, isolated_home, line, message):
    res = run_builtin(line, session)
    assert err(res) == [message]
    assert not res.cwd_changed
    assert session.cwd == isolated_home


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_cd_permission_denied(session, isolated_home):
    locked = isolated_home / "locked"
    locked.mkdir(mode=0o600)
    try:
        assert err(run_builtin("cd locked", session)) == ["cd: permission denied: locked"]
    finally:
        locked.chmod(0o700)


def test_pwd(session, isolated_home):
    assert out(run_builtin("pwd", session)) == [str(isolated_home)]


# --- export / unset -------------------------------------------------------------------------


def test_export_values_and_quotes(session):
    run_builtin("export A=1 B=\"two words\" C='$X literal' D=$X-x E=${X}y F=", session)
    env = session.env
    assert (env["A"], env["B"], env["C"], env["D"], env["E"], env["F"]) == (
        "1",
        "two words",
        "$X literal",
        "1-x",
        "1y",
        "",
    )


def test_export_path_append_and_tilde(session, isolated_home):
    session.env["PATH"] = "/usr/bin"
    run_builtin("export PATH=$PATH:~/bin", session)
    assert session.env["PATH"] == f"/usr/bin:{isolated_home}/bin"


def test_export_errors(session):
    res = run_builtin("export 1BAD=x GOOD=y -f", session)
    assert err(res) == ["export: not a valid identifier: 1BAD=x", "export: unsupported option: -f"]
    assert session.env["GOOD"] == "y"


def test_export_lists_sorted(session):
    lines = out(run_builtin("export", session))
    assert lines == sorted(lines)
    assert 'declare -x X="1"' in lines


def test_unset(session):
    run_builtin("unset X NOT_SET", session)
    assert "X" not in session.env
    assert err(run_builtin("unset 9x", session)) == ["unset: not a valid identifier: 9x"]


def test_session_env_hides_app_keys_and_pagers():
    env = Session.create(base_env={k: "secret" for k in PRIVATE_ENV_KEYS} | {"COLORTERM": "x"}).env
    assert not PRIVATE_ENV_KEYS & env.keys()
    assert "COLORTERM" not in env
    assert env["PAGER"] == "cat" and env["GIT_PAGER"] == "cat"
    assert env["TERM"] == "xterm"


def test_session_env_adds_existing_user_bin_dirs(tmp_path):
    (tmp_path / ".local" / "bin").mkdir(parents=True)
    env = Session.create(base_env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}).env
    # ~/bin does not exist, so only ~/.local/bin is added, in front (as ~/.profile does)
    assert env["PATH"] == f"{tmp_path}/.local/bin:/usr/bin:/bin"


def test_session_env_does_not_duplicate_user_bin_dir(tmp_path):
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    path = f"/usr/bin:{local_bin}"
    env = Session.create(base_env={"HOME": str(tmp_path), "PATH": path}).env
    assert env["PATH"] == path


# --- the rest -----------------------------------------------------------------------------


def test_clear_exit_help(session):
    assert run_builtin("clear", session).action is Action.CLEAR
    assert run_builtin("exit", session).action is Action.EXIT
    help_lines = run_builtin("help", session).lines
    assert any("cd [dir|-|~]" in text for text, _ in help_lines)
    assert all(kind is LineKind.SYSTEM for _, kind in help_lines)


def test_history(session):
    history = ["ls", "pwd", "history"]
    assert out(run_builtin("history", session, history)) == ["1  ls", "2  pwd", "3  history"]
    assert out(run_builtin("history 2", session, history)) == ["2  pwd", "3  history"]
    assert err(run_builtin("history x", session, history)) == ["history: usage: history [N]"]


@pytest.mark.parametrize(
    "line",
    [
        "ls -la",
        "",
        "   ",
        "cdx",
        "echo cd",
        "cd proj && ls",
        "cd proj; ls",
        "history | grep x",
        "export A=$(date)",
        "export A=`date`",
        "pwd > out.txt",
        "FOO=1 cd proj",
    ],
)
def test_not_builtins_fall_through(session, line):
    assert run_builtin(line, session) is None


@pytest.mark.parametrize(
    ("line", "words"),
    [
        ("a  b", ["a", "b"]),
        ("'a b' \"c d\"", ["a b", "c d"]),
        ("a\\ b", ["a b"]),
        ('"x\\"y"', ['x"y']),
        ("''", [""]),
        ("$NOPE", []),
        ('"$NOPE"', [""]),
        ("a$", ["a$"]),
        ('"$X"', ["1"]),
        ("'$X'", ["$X"]),
    ],
)
def test_split_words(line, words):
    assert split_words(line, {"X": "1"}, Path("/nonexistent")) == words


def test_split_words_unterminated_quote_needs_shell():
    assert split_words("cd 'abc", {}, Path("/")) is None


def test_help_lists_keyboard_navigation(session):
    text = "\n".join(t for t, _ in run_builtin("help", session).lines)
    for keys in (
        "Alt+R run",
        "Ctrl+2 History",
        "Ctrl+3 Favourites",
        "Ctrl+4 output",
        "F6 cycle",
        "F2 edit",
        "docs/KEYBOARD-SHORTCUTS.md",
    ):
        assert keys in text
