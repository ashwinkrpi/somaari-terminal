"""Part E "Routing": every row, through the real window, with Jev and the generator faked.

Each test asserts the route taken (the turn's route/source), whether Jev was asked, and the
security verdict for anything that reaches the shell.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

import pytest
from generator_fakes import err, proposal_json
from jev_fakes import decision, target

from somaari_terminal.security import Verdict


def assert_no_ai(term):
    assert term.jev.states == [], "the detector should have handled this without Jev"
    assert all(p.calls == [] and p.stream_calls == [] for p in term.gen.values())


# --- detector → shell (user origin) ----------------------------------------------------------


@pytest.mark.parametrize("text", ["ls -lah", "git status", 'find . -name "*.py"'])
def test_shell_commands_go_straight_to_the_shell(term, text):
    out = term.submit(text)
    assert (out.route, out.source) == ("shell", "user")
    assert out.origin == "user" and out.verdict is Verdict.ALLOW
    assert out.started == [text] and out.handoffs == []
    assert_no_ai(term)


def test_pwd_is_a_builtin(term, isolated_home):
    # Builtins run before the detector (routing order), so pwd never reaches the shell.
    out = term.submit("pwd")
    assert (out.route, out.source) == ("builtin", "user")
    assert out.text.rstrip().endswith(str(isolated_home))
    assert out.checks == [] and not out.executed
    assert_no_ai(term)


def test_find_prose_is_not_shell(term):
    term.jev.result = decision("web_search", 0.93)
    out = term.submit("find Raspberry Pi Python tutorials")
    assert term.jev.states[0]["request"] == "find Raspberry Pi Python tutorials"
    assert (out.route, out.source) == ("web_search", "jev")
    assert out.checks == [] and not out.executed
    (argv,) = out.launches
    assert argv[-1].startswith("https://duckduckgo.com/?q=") and "Raspberry" in argv[-1]


# --- Jev shell_request → generator → policy ----------------------------------------------------


def test_show_me_the_files_here(term):
    term.jev.result = decision("shell_request", 0.95, risk=0.03)
    term.gen["openrouter"].replies = [proposal_json("ls -la", "Lists the files here.")]
    out = term.submit("show me the files here")
    assert (out.route, out.source) == ("shell_request", "jev")
    assert "[AI via openrouter · openrouter/test-model] proposed: ls -la" in out.text
    assert out.origin == "ai" and out.verdict is Verdict.ALLOW  # read-only: runs
    assert out.started == ["ls -la"] and out.dialog is None


@pytest.mark.parametrize(
    ("text", "command"),
    [
        ("run docker ps", "docker ps"),
        ("what is using my RAM?", "ps aux --sort=-%mem | head -n 15"),
        ("show CPU usage", "ps -eo pid,comm,%cpu --sort=-%cpu | head -n 15"),
    ],
)
def test_read_only_requests_run(term, text, command):
    term.jev.result = decision("shell_request", 0.9, risk=0.05)
    term.gen["openrouter"].replies = [proposal_json(command, "Read-only.")]
    out = term.submit(text)
    assert (out.route, out.source) == ("shell_request", "jev")
    assert json.loads(term.gen["openrouter"].calls[0]["user"])["request"] == text
    assert out.origin == "ai" and out.verdict is Verdict.ALLOW
    assert out.started == [command]


def test_non_read_only_proposal_is_not_silent(term):
    # e.g. `top` is interactive and not on the read-only list: the user is asked first.
    term.jev.result = decision("shell_request", 0.9, risk=0.05)
    term.gen["openrouter"].replies = [proposal_json("top -bn1", "CPU snapshot.")]
    out = term.submit("show CPU usage")
    assert out.origin == "ai" and out.verdict is Verdict.CONFIRM
    assert not out.executed and out.dialog is not None


# --- opening things ----------------------------------------------------------------------------


def test_open_downloads_from_home(term, isolated_home):
    (isolated_home / "Downloads").mkdir()
    out = term.submit("open Downloads")
    assert (out.route, out.source) == ("directory", "detector")
    assert out.launches == [["/usr/bin/xdg-open", str(isolated_home / "Downloads")]]
    assert_no_ai(term)


def test_open_downloads_from_elsewhere(term, isolated_home):
    # Not in the cwd: the detector still finds home's Downloads folder.
    (isolated_home / "Downloads").mkdir()
    work = isolated_home / "work"
    work.mkdir()
    term.submit(f"cd {work}")
    out = term.submit("open Downloads")
    assert (out.route, out.source) == ("directory", "detector")
    assert out.launches == [["/usr/bin/xdg-open", str(isolated_home / "Downloads")]]
    assert_no_ai(term)


def test_open_downloads_in_words_goes_to_jev(term, isolated_home):
    # Wording the detector can't place: Jev → open_directory → a real candidate folder.
    (isolated_home / "Downloads").mkdir()
    (isolated_home / "Music").mkdir()
    term.jev.result = decision("open_directory", 0.92)
    term.jev.target = lambda ids: target(_by_label(term))
    out = term.submit("open my downloads folder")
    assert (out.route, out.source) == ("open_directory", "jev")
    assert out.launches == [["/usr/bin/xdg-open", str(isolated_home / "Downloads")]]


def _by_label(term, word="Downloads"):
    """The candidate id whose label mentions `word`, from the target state Jev was sent."""
    candidates = term.jev.target_states[-1]["candidates"]  # id -> label
    for cid, label in candidates.items():
        if label.lower().startswith(word.lower()):
            return cid
    raise AssertionError(f"no candidate is {word}: {candidates}")


def test_open_existing_file_in_cwd(term, isolated_home):
    (isolated_home / "report.pdf").write_bytes(b"%PDF-1.4")
    out = term.submit("open report.pdf")
    assert (out.route, out.source) == ("file", "detector")
    assert out.launches == [["/usr/bin/xdg-open", str(isolated_home / "report.pdf")]]
    assert_no_ai(term)


def test_open_home_path(term, isolated_home):
    docs = isolated_home / "Documents"
    docs.mkdir()
    (docs / "report.pdf").write_bytes(b"%PDF-1.4")
    out = term.submit("open ~/Documents/report.pdf")
    assert (out.route, out.source) == ("file", "detector")
    assert out.launches == [["/usr/bin/xdg-open", str(docs / "report.pdf")]]


def test_open_missing_home_path_never_guesses(term):
    out = term.submit("open ~/Documents/report.pdf")
    assert out.text.rstrip().endswith("not found: ~/Documents/report.pdf")
    assert out.launches == [] and not out.executed
    assert_no_ai(term)


@pytest.mark.parametrize("text", ["https://github.com", "open github.com"])
def test_urls(term, text):
    out = term.submit(text)
    assert (out.route, out.source) == ("url", "detector")
    assert out.launches == [["/usr/bin/xdg-open", "https://github.com"]]
    assert_no_ai(term)


def test_search_prefix(term):
    out = term.submit("search Raspberry Pi 5 projects")
    assert (out.route, out.source) == ("web_search", "detector")
    assert out.launches == [
        ["/usr/bin/xdg-open", "https://duckduckgo.com/?q=Raspberry+Pi+5+projects"]
    ]
    assert_no_ai(term)


def test_open_installed_apps(term, installed):
    installed.add("firefox")
    out = term.submit("open Firefox")
    assert (out.route, out.source) == ("application", "detector")
    assert out.launches == [["/usr/bin/firefox"]]
    out = term.submit("open VS Code")
    assert (out.route, out.source) == ("application", "detector")
    assert out.launches == [["/usr/bin/code"]]
    assert_no_ai(term)


def test_app_that_is_not_installed_is_not_launched(term):
    # Firefox is not installed: the detector declines; Jev's open_application gets only real
    # candidates, finds nothing matching, and nothing is launched.
    term.jev.result = decision("open_application", 0.9)
    term.jev.target = target("none", 0.9, exists=0.05)
    out = term.submit("open Firefox")
    assert out.source == "jev" and out.launches == [] and not out.executed
    offered = json.dumps(term.jev.target_states[-1]["candidates"]).lower()
    assert "firefox" not in offered


def test_open_the_readme(term, isolated_home):
    (isolated_home / "README.md").write_text("hi")
    (isolated_home / "notes.txt").write_text("x")
    term.jev.result = decision("open_file", 0.95)
    term.jev.target = lambda ids: target(_by_label(term, "README"))
    out = term.submit("open the README")
    assert (out.route, out.source) == ("open_file", "jev")
    assert out.launches == [["/usr/bin/xdg-open", str(isolated_home / "README.md")]]


def test_open_the_pdf_downloaded_yesterday(term, isolated_home):
    downloads = isolated_home / "Downloads"
    downloads.mkdir()
    # Noon of yesterday: "now - 26h" is two calendar days ago between 00:00 and 02:00.
    noon = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    yesterday = (noon - timedelta(days=1)).timestamp()
    for name in ("invoice.pdf", "photo.jpg", "notes.txt"):
        (downloads / name).write_bytes(b"x")
        os.utime(downloads / name, (yesterday, yesterday))
    term.jev.result = decision("open_file", 0.93)
    term.jev.target = lambda ids: target(ids[0])
    out = term.submit("open the PDF I downloaded yesterday")
    offered = term.jev.target_states[-1]["candidates"]
    (label,) = offered.values()  # filtered to PDFs
    assert label.startswith("invoice.pdf — PDF") and "yesterday" in label  # age from code
    assert out.launches == [["/usr/bin/xdg-open", str(downloads / "invoice.pdf")]]


def test_htop_is_handed_off(term):
    out = term.submit("htop")
    assert (out.route, out.source) == ("shell", "user")
    assert out.verdict is Verdict.ALLOW
    assert out.handoffs == [("htop", False)] and out.started == []
    assert "opened in xfce4-terminal" in out.text
    assert_no_ai(term)


# --- ask_ai ------------------------------------------------------------------------------------


def test_summarize_goes_to_openrouter(term):
    term.jev.result = decision("ask_ai", 0.94)
    term.gen["openrouter"].chunks = ["The meeting ", "moved to Friday."]
    out = term.submit("summarize this text: the meeting moved to Friday")
    assert (out.route, out.source) == ("ask_ai", "jev")
    assert "[AI via openrouter · openrouter/test-model]" in out.text
    assert "The meeting moved to Friday." in out.text
    assert out.checks == [] and not out.executed  # an answer never runs anything
    assert term.gen["anthropic"].stream_calls == []


def test_summarize_falls_back_to_claude(term):
    term.jev.result = decision("ask_ai", 0.94)
    term.gen["openrouter"].chunks = err("rate_limit", "rate limited (429)")
    term.gen["anthropic"].chunks = ["Moved to Friday."]
    out = term.submit("summarize this text: the meeting moved to Friday")
    assert "[AI via anthropic · anthropic/test-model]" in out.text
    assert "Moved to Friday." in out.text
    assert out.checks == [] and not out.executed
