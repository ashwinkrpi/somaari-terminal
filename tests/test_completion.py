"""Tab completion (completion.py): paths and executables, local only."""

from __future__ import annotations

import os
import time

import pytest

from somaari_terminal import completion
from somaari_terminal.completion import Completion, complete


@pytest.fixture
def bin_dir(tmp_path):
    d = tmp_path / "bin"
    d.mkdir()
    for name, mode in (
        ("mytool", 0o755),
        ("mytoolkit", 0o755),
        ("mydata", 0o644),
        ("grepx", 0o755),
    ):
        (d / name).write_text("#!/bin/sh\n")
        (d / name).chmod(mode)
    return d


@pytest.fixture
def work(tmp_path, isolated_home):
    d = tmp_path / "work"
    d.mkdir()
    (d / "notes.txt").write_text("x")
    (d / "notebook").mkdir()
    (d / "my file.txt").write_text("x")
    (d / ".hidden").write_text("x")
    (d / "run.sh").write_text("x")
    (isolated_home / "Documents").mkdir()
    return d


def env_for(bin_dir, home):
    return {"PATH": str(bin_dir), "HOME": str(home)}


def at_end(line, cwd, env):
    return complete(line, len(line), cwd, env)


def test_executable_in_command_position(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("mytoolk", work, env) == Completion("mytoolkit ", 10)
    # Two executables share "mytool": extend to it, then list both.
    assert at_end("myt", work, env) == Completion("mytool", 6)
    listed = at_end("mytool", work, env)
    assert listed.matches == ("mytool", "mytoolkit") and listed.line == "mytool"


def test_non_executables_and_builtins(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("myd", work, env) is None  # not executable
    assert at_end("hist", work, env) == Completion("history ", 8)


def test_command_position_after_operators(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("ls | gre", work, env).line == "ls | grepx "
    assert at_end("true && gre", work, env).line == "true && grepx "
    # An argument is a path, not a command.
    assert at_end("echo gre", work, env) is None


def test_paths_complete_with_dir_slash(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("cat no", work, env).line == "cat note"
    assert at_end("cat note", work, env).matches == ("notebook/", "notes.txt")
    assert at_end("cd noteb", work, env).line == "cd notebook/"
    assert at_end("cat notes", work, env).line == "cat notes.txt "


def test_hidden_only_when_asked(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("cat .h", work, env).line == "cat .hidden "
    assert at_end("cat ", work, env).matches  # lists visible entries
    assert ".hidden" not in at_end("cat ", work, env).matches


def test_home_and_subdirs(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("ls ~/Doc", work, env).line == "ls ~/Documents/"
    assert at_end("ls ~", work, env).line == "ls ~/"
    assert at_end("cat notebook/", work, env) is None  # empty folder
    (work / "notebook" / "page.md").write_text("x")
    assert at_end("cat notebook/p", work, env).line == "cat notebook/page.md "
    assert at_end("./ru", work, env).line == "./run.sh "


def test_spaces_are_escaped_or_quoted(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("cat my", work, env).line == "cat my\\ file.txt "
    assert at_end("cat my\\ f", work, env).line == "cat my\\ file.txt "
    assert at_end("cat 'my f", work, env).line == "cat 'my file.txt' "


def test_cursor_in_the_middle(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    result = complete("cat notes -n", 9, work, env)
    assert result == Completion("cat notes.txt -n", 14)


def test_nothing_to_complete(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("", work, env) is None
    assert at_end("ls | ", work, env) is None
    assert at_end("cat zzz", work, env) is None
    assert at_end("cat missing/dir/x", work, env) is None


def test_executable_cache_refreshes(bin_dir, work, isolated_home):
    env = env_for(bin_dir, isolated_home)
    assert at_end("newt", work, env) is None
    tool = bin_dir / "newtool"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    later = time.time() + 5
    os.utime(bin_dir, (later, later))  # mtime granularity: make the change visible
    assert at_end("newt", work, env).line == "newtool "


def test_huge_directory_is_capped(tmp_path, monkeypatch, isolated_home):
    monkeypatch.setattr(completion, "MAX_ENTRIES_PER_DIR", 5)
    for i in range(20):
        (tmp_path / f"f{i:02d}").write_text("x")
    result = at_end("cat f", tmp_path, {"PATH": "", "HOME": str(isolated_home)})
    assert result is not None and len(result.matches) <= 5
