"""Deterministic detector: table-driven routing (Part E rows that need no AI) plus tricky cases.

Uses a fake `which` so results don't depend on what this machine has installed, and a
temporary home/cwd so paths are predictable.
"""

from __future__ import annotations

import time

import pytest

from somaari_terminal.config import AppConfig
from somaari_terminal.detector import (
    DetectContext,
    detect,
    find_app,
    find_url,
    looks_like_prose,
    search_query,
)
from somaari_terminal.models import Intent
from somaari_terminal.openers import AppRegistry

_COMMANDS = """
    ls pwd git find echo printf apt docker cat cp mv grep who open look make python3
    sudo kill mkdir ping code thunar htop top systemctl tail df free uptime whoami gio
"""
INSTALLED = set(_COMMANDS.split())


def fake_which(name):
    if "/" in name:
        return None
    return f"/usr/bin/{name}" if name in INSTALLED else None


@pytest.fixture
def home(isolated_home):
    (isolated_home / "Downloads").mkdir()
    (isolated_home / "Documents").mkdir()
    return isolated_home


@pytest.fixture
def cwd(home):
    work = home / "work"
    work.mkdir()
    for name in ("report.pdf", "README.md", "notes.md", "My File.pdf", "setup.py"):
        (work / name).write_text("x")
    (work / "src").mkdir()
    (work / "git").mkdir()  # a folder named like a command
    script = work / "script.sh"
    script.write_text("#!/bin/sh\necho hi\n")
    script.chmod(0o755)
    return work


@pytest.fixture
def ctx(home, cwd, tmp_path):
    apps_dir = tmp_path / "share" / "applications"
    apps_dir.mkdir(parents=True)
    (apps_dir / "brave-browser.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Brave Web Browser\nExec=brave-browser %U\n"
    )
    INSTALLED.add("brave-browser")
    registry = AppRegistry(
        AppConfig().applications.aliases, data_dirs=[tmp_path / "share"], which=fake_which
    )
    return DetectContext(
        cwd=cwd,
        env={"HOME": str(home), "PROJ": str(cwd)},
        apps=registry,
        search_prefixes=AppConfig().search.prefixes,
        which_fn=fake_which,
    )


def route(text, ctx):
    d = detect(text, ctx)
    if d is None:
        return None
    value = d.command or d.target or d.search_query or d.application or d.reason
    return d.intent, value


# --- Part E routing table (the rows that don't need AI) ---------------------------------------

SHELL = [
    "ls -lah",
    "pwd",
    "git status",
    'find . -name "*.py"',
    "find . -name '*.py'",
    "htop",  # routed as shell; the executor hands it off to xfce4-terminal
]


@pytest.mark.parametrize("text", SHELL)
def test_part_e_shell(ctx, text):
    assert route(text, ctx) == (Intent.SHELL, text)


@pytest.mark.parametrize(
    "text",
    [
        "find Raspberry Pi Python tutorials",  # prose, not `find`
        "show me the files here",
        "run docker ps",
        "what is using my RAM?",
        "show CPU usage",
        "delete all temporary files",
        "summarize this text: hello world",
        "open the README",
        "open the PDF I downloaded yesterday",
    ],
)
def test_part_e_left_for_ai(ctx, text):
    assert detect(text, ctx) is None


def test_part_e_open_downloads(ctx, home):
    assert route("open Downloads", ctx) == (Intent.DIRECTORY, str(home / "Downloads"))


def test_part_e_open_report_in_cwd(ctx, cwd):
    assert route("open report.pdf", ctx) == (Intent.FILE, str(cwd / "report.pdf"))


def test_part_e_open_missing_document_is_not_guessed(ctx, home):
    assert route("open ~/Documents/report.pdf", ctx) == (
        Intent.UNKNOWN,
        "not found: ~/Documents/report.pdf",
    )
    (home / "Documents" / "report.pdf").write_text("x")
    assert route("open ~/Documents/report.pdf", ctx) == (
        Intent.FILE,
        str(home / "Documents" / "report.pdf"),
    )


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("https://github.com", "https://github.com"),
        ("open github.com", "https://github.com"),
        ("github.com", "https://github.com"),
        ("docs.python.org/3", "https://docs.python.org/3"),
        ("visit www.raspberrypi.com/software", "https://www.raspberrypi.com/software"),
        ("http://example.org/a?b=1#c", "http://example.org/a?b=1#c"),
        ("localhost:5678", "http://localhost:5678"),
        ("localhost:8080/api", "http://localhost:8080/api"),
        ("192.168.1.10:8123", "http://192.168.1.10:8123"),
        ("GitHub.COM", "https://GitHub.COM"),
    ],
)
def test_part_e_urls(ctx, text, url):
    assert route(text, ctx) == (Intent.URL, url)


def test_part_e_search(ctx):
    assert route("search Raspberry Pi 5 projects", ctx) == (
        Intent.WEB_SEARCH,
        "Raspberry Pi 5 projects",
    )


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("open VS Code", "VS Code"),
        ("open vscode", "vscode"),
        ("launch code", "code"),
        ("start files", "files"),
        ("vs code", "vs code"),  # bare alias
        ("open brave", "brave"),  # .desktop entry by first word
        ("open Brave Web Browser", "Brave Web Browser"),
    ],
)
def test_part_e_applications(ctx, text, name):
    assert route(text, ctx) == (Intent.APPLICATION, name)


def test_part_e_app_not_installed(ctx):
    assert detect("open Firefox", ctx) is None
    assert detect("open text editor", ctx) is None  # alias to mousepad, which isn't installed


# --- tricky cases -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "cd Downloads",  # builtin, never stolen by the path step
        "export A=1",
        "history",
        "git status",  # a folder named git exists in cwd
        "./script.sh",  # executable file: run, don't open
        "echo hello there my friend",  # free-text command
        "echo Hello World",
        "apt install htop vim curl",  # package names after a subcommand
        "sudo apt update",
        "sudo -E apt install python3-venv",
        "FOO=1 make",
        "ls | grep x",
        "cat README.md notes.md",
        "cp a b",
        "mkdir photos videos music",
        "grep -r TODO src",
        "ping -c 3 127.0.0.1",
        "python3 --version",
        "docker ps",
        "systemctl status ssh",
        "git commit -m 'fix the bug in the parser'",
        "for i in 1 2 3; do echo $i; done",
        "tail -f /var/log/syslog",
        "kill 1234",
        "open",  # bare `open` is just a command with no arguments
    ],
)
def test_tricky_shell(ctx, text):
    assert route(text, ctx) == (Intent.SHELL, text)


@pytest.mark.parametrize(
    "text",
    [
        "who is logged in",
        "find all my python files",
        "git show me the log",
        "kill all chrome tabs",
        "make me a sandwich please",
        "ls what is here?",
        "gti status",  # typo: not a command
        "nosuchcommand --help",
        "open nothing-here",  # verb form never falls through to /usr/bin/open
        "show",
        "search",  # prefix with no query
    ],
)
def test_tricky_not_shell(ctx, text):
    assert detect(text, ctx) is None


@pytest.mark.parametrize(
    ("text", "relative"),
    [
        ("README.md", "README.md"),  # .md is not a TLD here: a file, never a website
        ("notes.md", "notes.md"),
        ("setup.py", "setup.py"),
        ("src", "src"),
        ("open My File.pdf", "My File.pdf"),
        ('open "My File.pdf"', "My File.pdf"),
        ("My\\ File.pdf", "My File.pdf"),
        ("open $PROJ/report.pdf", "report.pdf"),
        ("show report.pdf", "report.pdf"),
        ("./report.pdf", "report.pdf"),
    ],
)
def test_existing_paths(ctx, cwd, text, relative):
    decision = detect(text, ctx)
    target = cwd / relative
    expected = Intent.DIRECTORY if target.is_dir() else Intent.FILE
    assert (decision.intent, decision.target) == (expected, str(target))
    assert decision.source == "detector"


@pytest.mark.parametrize(
    ("text", "relative"),
    [("~/Downloads", "Downloads"), ("~", "."), ("open downloads", "Downloads"), ("$HOME", ".")],
)
def test_home_paths(ctx, home, text, relative):
    decision = detect(text, ctx)
    assert decision.intent is Intent.DIRECTORY
    assert decision.target == str((home / relative).resolve())


def test_existing_path_beats_url(ctx, cwd):
    (cwd / "example.com").write_text("x")
    assert route("example.com", ctx) == (Intent.FILE, str(cwd / "example.com"))
    assert route("open example.com", ctx) == (Intent.FILE, str(cwd / "example.com"))


@pytest.mark.parametrize(
    "text",
    [
        "notes.txt",
        "file.zip",
        "archive.tar.gz",
        "setup.sh",
        "1.2.3.4",
        "999.1.1.1:80",
        "ftp://x.org",
    ],
)
def test_not_urls(ctx, text):
    decision = detect(text, ctx)
    assert decision is None or decision.intent is not Intent.URL


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("open missing.pdf", "not found: missing.pdf"),
        ("open ./nope", "not found: ./nope"),
        ("show ~/nowhere/x", "not found: ~/nowhere/x"),
    ],
)
def test_verb_with_missing_path_reports_not_found(ctx, text, reason):
    assert route(text, ctx) == (Intent.UNKNOWN, reason)


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("? pi gpio", "pi gpio"),
        ("?pi gpio", "pi gpio"),
        ("search for raspberry pi 5", "raspberry pi 5"),
        ('search for "exact phrase"', "exact phrase"),
        ("Search Raspberry Pi", "Raspberry Pi"),
        ("google rust traits", "rust traits"),
        ("look up gpio pins", "gpio pins"),  # `look` is a real command; the prefix wins
        ("ddg pi hole", "pi hole"),
    ],
)
def test_search_prefixes(ctx, text, query):
    assert route(text, ctx) == (Intent.WEB_SEARCH, query)


def test_search_prefix_needs_word_boundary():
    assert search_query("searching things", ["search"]) is None
    assert search_query("googled it", ["google"]) is None
    assert search_query("?", ["?"]) is None


def test_shell_decisions_are_user_origin(ctx):
    assert detect("ls -la", ctx).source == "user"
    assert detect("github.com", ctx).source == "detector"


@pytest.mark.parametrize(
    ("program", "args", "prose"),
    [
        ("find", ["Raspberry", "Pi", "Python", "tutorials"], True),
        ("find", [".", "-name", "'*.py'"], False),
        ("ls", [], False),
        ("ls", ["what?"], True),
        ("cp", ["a", "b"], False),
        ("grep", ["hello", "world", "file"], False),  # names command: longer runs allowed
        ("man", ["the", "ls", "command"], True),  # stopword
        ("apt", ["install", "vim", "htop", "curl", "git", "tree"], False),  # package names
        ("apt", ["install", "the", "latest", "python"], True),  # stopwords still count
    ],
)
def test_looks_like_prose(tmp_path, program, args, prose):
    assert looks_like_prose(program, args, tmp_path) is prose


def test_detection_is_fast(ctx):
    inputs = [
        *SHELL,
        "find Raspberry Pi Python tutorials",
        "open Downloads",
        "open brave",
        "https://github.com",
        "search pi",
        "open VS Code",
        "open Firefox",
        "README.md",
    ]
    for text in inputs:
        started = time.perf_counter()
        detect(text, ctx)
        assert time.perf_counter() - started < 0.1, text


# --- chooser helpers (Stage 10) ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("that github.com page", "https://github.com"),
        ("look at (https://example.org/a?b=1) now", "https://example.org/a?b=1"),
        ("localhost:8080 dashboard", "http://localhost:8080"),
        ("pi cases", None),
        ("open report.pdf", None),  # an existing file is not a URL
    ],
)
def test_find_url(ctx, text, url):
    assert find_url(text, ctx) == url


@pytest.mark.parametrize(
    ("text", "app"),
    [
        ("launch vs code please", "code"),  # one word that names an installed app
        ("vs code", "vs code"),
        ("maybe brave?", "Brave Web Browser"),
        ("the files", "files"),
        ("pi cases", None),
        ("open text editor", "editor"),  # mousepad isn't installed; `editor` (code) is
        ("open mousepad", None),
    ],
)
def test_find_app(ctx, text, app):
    assert find_app(text, ctx) == app
