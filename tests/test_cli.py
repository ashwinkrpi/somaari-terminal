"""The command-line front end (cli.py): scripted input, no terminal, no Qt."""

from __future__ import annotations

import base64
import os
import pty
import subprocess
import sys
from pathlib import Path

import pytest
from cli_fakes import make_cli, run_cli
from generator_fakes import fake_generator, proposal_json
from jev_fakes import TEST_KEY, FakeClassifier, decision

from somaari_terminal import __main__ as main_mod
from somaari_terminal import cli as cli_mod
from somaari_terminal import openers
from somaari_terminal.cli import CONFIRM_PROMPT, complete_word, open_headless
from somaari_terminal.config import AppConfig
from somaari_terminal.models import Intent, RouteDecision

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def in_home(isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    return isolated_home


def with_ai(cli, monkeypatch, result=None):
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    fake = FakeClassifier(result or decision("web_search", 0.93))
    cli.ctl.jev = fake
    cli.ctl.generator = fake_generator()
    return fake


# --- the prompt loop -------------------------------------------------------------------------


def test_greeting_and_exit_on_ctrl_d():
    cli, out = run_cli()
    assert out.startswith("somaari-terminal ")
    assert "`help`" in out.splitlines()[0]
    assert cli.reader.prompts == ["somaari ~ $ "]


def test_no_display_notice():
    cli = make_cli()
    assert cli.run(announce=True) == 0
    assert cli.out.getvalue().startswith("no display here — running in command-line mode")


def test_builtins_and_prompt_follow_cwd(in_home):
    (in_home / "work").mkdir()
    cli, out = run_cli("pwd", "cd work", "pwd", "exit", "never reached")
    assert f"{in_home}\n" in out and f"{in_home}/work\n" in out
    assert cli.reader.prompts == ["somaari ~ $ ", "somaari ~ $ ", "somaari ~/work $ "] + [
        "somaari ~/work $ "
    ]
    assert cli.reader.lines == ["never reached"]  # exit left the loop


def test_timestamps_in_the_prompt():
    cfg = AppConfig.model_validate({"ui": {"timestamps": True}})
    cli, _ = run_cli(cfg=cfg)
    assert cli.reader.prompts[0].startswith("[") and cli.reader.prompts[0].endswith(" somaari ~ $ ")


def test_shell_command_runs(in_home):
    cli, out = run_cli("echo hello-cli")
    assert "hello-cli\n[exit 0 · " in out
    assert "\r" not in out  # not a terminal: plain newlines
    assert cli.ctl.turns.recent(1)[0].route == "shell"


def test_ctrl_c_at_the_prompt_drops_the_line():
    cli, out = run_cli(KeyboardInterrupt, "echo after")
    assert "after\n" in out


def test_recall_skips_blank_and_repeated_lines():
    cli, _ = run_cli("pwd", "pwd", "  ", "help")
    assert cli.reader.history == ["pwd", "help"]
    assert list(cli.recall_history()) == ["pwd", "help"]


def test_history_builtin_lists_recall():
    _, out = run_cli("pwd", "history")
    assert "1  pwd\n2  history\n" in out


def test_shell_history_file_feeds_recall_and_gets_new_commands(in_home):
    history = in_home / "hist"
    history.write_text("ls -la\ngit status\n")
    cfg = AppConfig.model_validate({"history": {"shell_history_file": str(history)}})
    cli, _ = run_cli("echo ran-here", cfg=cfg)
    assert cli.reader.history == ["ls -la", "git status", "echo ran-here"]
    assert history.read_text().splitlines()[-1] == "echo ran-here"


def test_colour_only_when_asked():
    plain = make_cli()
    plain.show_line("note", cli_mod.OutputKind.SYSTEM)
    assert plain.out.getvalue() == "note\n"
    painted = make_cli(colour=True)
    painted.show_line("note", cli_mod.OutputKind.SYSTEM)
    assert painted.out.getvalue() == "\x1b[90mnote\x1b[0m\n"
    assert painted.prompt() == "\x01\x1b[36m\x02somaari ~ $\x01\x1b[0m\x02 "
    assert make_cli(tty=True, env={"NO_COLOR": "1"}).colour is False
    assert make_cli(tty=True).colour is True


# --- confirmation ----------------------------------------------------------------------------


def confirm_cli(in_home, *answers):
    (in_home / "scratch").mkdir()
    cli = make_cli("rm -rf scratch", *answers)
    started = []
    cli.start_command = started.append
    cli.run()
    return cli, started


def test_confirm_yes_runs(in_home):
    cli, started = confirm_cli(in_home, "y")
    out = cli.out.getvalue()
    assert "This command needs your confirmation before it runs." in out
    assert "Typed by you:\n    rm -rf scratch\nWhy:\n  • " in out
    assert cli.reader.asked == [CONFIRM_PROMPT]
    assert started == ["rm -rf scratch"]


@pytest.mark.parametrize("answer", ["n", "", "maybe", "yess", KeyboardInterrupt])
def test_confirm_anything_else_cancels_and_keeps_the_command(in_home, answer):
    cli, started = confirm_cli(in_home, answer)
    assert started == []
    assert "cancelled — nothing was run" in cli.out.getvalue()
    assert cli.reader.prefills[-1] == "rm -rf scratch"  # back on the line to edit


def test_confirm_at_end_of_input_is_no(in_home):
    cli, started = confirm_cli(in_home)  # the script ends: EOF at the y/N prompt
    assert started == []


def test_blocked_command_never_prompts():
    cli = make_cli("rm -rf /", "y")
    started = []
    cli.start_command = started.append
    cli.run()
    out = cli.out.getvalue()
    assert "blocked: " in out
    assert cli.reader.asked == [] and started == []
    assert "Run this?" not in out


def test_ai_proposal_is_confirmed_and_declined_one_comes_back(in_home, monkeypatch):
    cli = make_cli("delete my notes file", "n")
    ai = with_ai(cli, monkeypatch, decision("shell_request", 0.95))
    cli.ctl.generator._providers["openrouter"].replies = [proposal_json("rm notes.txt", "Deletes.")]
    started = []
    cli.start_command = started.append
    cli.run()
    out = cli.out.getvalue()
    assert ai.states and "proposed: rm notes.txt" in out
    assert "Proposed by AI:\n    rm notes.txt\n" in out
    assert "edit instead" not in out  # GUI-only link
    assert started == [] and cli.reader.prefills[-1] == "rm notes.txt"


# --- AI wait, choosers -----------------------------------------------------------------------


def test_thinking_line_once_and_result(monkeypatch):
    cli = make_cli("find Raspberry Pi Python tutorials")
    with_ai(cli, monkeypatch)
    cli.run()
    out = cli.out.getvalue()
    assert out.count("thinking…") == 1
    assert "[AI] intent: web_search · 93%" in out
    assert "search, open it in your own browser: https://duckduckgo.com/?q=" in out


def test_ctrl_c_abandons_the_ai_lookup(monkeypatch):
    class Interrupted(FakeClassifier):
        def classify(self, state):
            raise KeyboardInterrupt

    cli = make_cli("find something for me please", "pwd")
    with_ai(cli, monkeypatch)
    cli.ctl.jev = Interrupted(decision())
    cli.run()
    out = cli.out.getvalue()
    assert "cancelled — AI lookup abandoned" in out
    assert out.rstrip().endswith(str(Path.cwd()))  # the prompt came back and pwd ran


def chooser_cli(monkeypatch, *answers):
    cli = make_cli("something quite vague here", *answers)
    with_ai(cli, monkeypatch, decision("web_search", 0.3))
    cli.run()
    return cli, cli.out.getvalue()


def test_chooser_lists_numbers_and_enter_cancels(monkeypatch):
    cli, out = chooser_cli(monkeypatch, "")
    options = [line for line in out.splitlines() if line.startswith("  1) ")]
    assert options and "Cancel" in out
    assert cli.reader.asked[0].startswith("Choose 1–") and "(Enter = cancel)" in cli.reader.asked[0]
    assert out.rstrip().endswith("cancelled — nothing was run")
    assert cli.ctl.choice_count == 0


def test_chooser_pick_by_number(monkeypatch):
    cli = make_cli("something quite vague here")
    with_ai(cli, monkeypatch, decision("web_search", 0.3))
    cli.ctl.start()
    cli.ctl.submit("something quite vague here")
    labels = [line.strip() for line in cli.out.getvalue().splitlines() if ") " in line[:6]]
    number = next(i for i, label in enumerate(labels, 1) if "Web search" in label)
    cli.reader.lines = [str(number)]
    cli._answer_choosers()
    assert "search, open it in your own browser:" in cli.out.getvalue()
    assert cli.ctl.choice_count == 0


def test_chooser_out_of_range_cancels(monkeypatch):
    cli, out = chooser_cli(monkeypatch, "99")
    assert out.rstrip().endswith("cancelled — nothing was run")


# --- openers without a display ---------------------------------------------------------------


def test_url_is_printed_not_opened(launches):
    _, out = run_cli("https://example.org")
    assert "no display — open it in your own browser: https://example.org" in out
    assert launches == []


def test_open_headless_messages(in_home):
    cfg = AppConfig()
    (in_home / "notes.txt").write_text("x")
    file = RouteDecision(intent=Intent.FILE, source="user", target="notes.txt")
    done = open_headless(file, cfg, in_home)
    assert done.message == "no display — it is at ~/notes.txt (try `less ~/notes.txt`)"
    assert done.opened == str(in_home / "notes.txt")
    folder = RouteDecision(intent=Intent.DIRECTORY, source="user", target=str(in_home))
    assert "(try `ls ~`)" in open_headless(folder, cfg, in_home).message
    search = RouteDecision(intent=Intent.WEB_SEARCH, source="user", search_query="pi gpio")
    assert "https://duckduckgo.com/?q=pi+gpio" in open_headless(search, cfg, in_home).message
    with pytest.raises(openers.OpenerError, match="not found"):
        open_headless(
            RouteDecision(intent=Intent.FILE, source="user", target="missing.txt"), cfg, in_home
        )
    with pytest.raises(openers.OpenerError, match="can't launch firefox without a display"):
        open_headless(
            RouteDecision(intent=Intent.APPLICATION, source="user", application="firefox"),
            cfg,
            in_home,
        )


def test_with_a_display_the_desktop_openers_are_used(launches, monkeypatch):
    import shutil

    real = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda n, *a, **k: "/usr/bin/xdg-open" if n == "xdg-open" else real(n)
    )
    cli, out = run_cli("https://example.org", env={"DISPLAY": ":0"})
    assert "opening https://example.org" in out
    assert launches and launches[0][0][-1] == "https://example.org"


def test_open_file_asks_for_a_path(in_home):
    (in_home / "notes.txt").write_text("x")
    cli = make_cli("notes.txt")
    cli.ctl.start()
    cli.pick_file()
    assert cli.reader.asked == ["File to open (Enter = cancel): "]
    assert "it is at ~/notes.txt" in cli.out.getvalue()
    cli.pick_file()  # nothing left to read: cancelled
    assert cli.out.getvalue().rstrip().endswith("cancelled — nothing was opened")


# --- clipboard -------------------------------------------------------------------------------


def test_copy_over_ssh_uses_osc52():
    cli = make_cli("about copy", tty=True, colour=False)
    cli.run()
    out = cli.out.getvalue()
    start = out.index("\x1b]52;c;") + len("\x1b]52;c;")
    payload = out[start : out.index("\x07", start)]
    assert "app_name: somaari-terminal" in base64.b64decode(payload).decode()
    assert "OSC 52" in out and "some terminals ignore it" in out


def test_copy_without_a_terminal_says_so():
    _, out = run_cli("about copy")
    assert "\x1b]52" not in out
    assert "no clipboard here" in out


def test_copy_with_a_display_uses_the_clipboard_tool(monkeypatch):
    copied = []
    monkeypatch.setattr(
        openers, "copy_to_clipboard", lambda text, env=None: copied.append(text) or "xclip"
    )
    _, out = run_cli("about copy", env={"DISPLAY": ":0"}, tty=True, colour=False)
    assert copied and "\x1b]52" not in out


def test_osc52_refuses_huge_text():
    assert openers.osc52("x" * 100_000) is None
    assert openers.osc52("hi") == "\x1b]52;c;aGk=\x07"


# --- hand-off and typed input ----------------------------------------------------------------


def test_full_screen_program_needs_a_terminal(monkeypatch):
    monkeypatch.setattr(cli_mod.subprocess, "call", lambda *a, **k: pytest.fail("ran"))
    cli = make_cli()
    cli.ctl.start()
    assert cli.hand_off("vim notes.txt", "vim") is None
    assert "`vim` needs an interactive terminal — not run" in cli.out.getvalue()


def test_full_screen_program_runs_on_the_terminal(monkeypatch, in_home):
    calls = []

    def call(argv, cwd=None, env=None):
        calls.append((argv, cwd))
        return 3

    monkeypatch.setattr(cli_mod.subprocess, "call", call)
    monkeypatch.setattr(cli_mod.termios, "tcgetattr", lambda fd: ["saved"])
    restored = []
    monkeypatch.setattr(
        cli_mod.termios, "tcsetattr", lambda fd, when, attrs: restored.append(attrs)
    )
    cli = make_cli(stdin_fd=99)
    cli.ctl.start()
    assert cli.hand_off("vim notes.txt", "vim") == "ran on the terminal"
    assert calls[0][0][1:] == ["-c", "vim notes.txt"] and calls[0][1] == in_home
    assert restored == [["saved"]]  # the terminal mode is put back
    assert "[exit 3]" in cli.out.getvalue()


def test_handoff_goes_through_the_cli_not_a_terminal_window(monkeypatch, launches):
    ran = []
    cli = make_cli("less notes.txt", stdin_fd=99)
    monkeypatch.setattr(cli, "_run_on_tty", lambda argv: ran.append(argv) or 0)
    cli.run()
    assert ran and ran[0][-1] == "less notes.txt"
    assert launches == []  # no xfce4-terminal
    assert cli.ctl.turns.recent(1)[0].result.note == "ran on the terminal"


def test_keys_typed_while_a_command_runs_reach_it():
    master, slave = pty.openpty()  # stands in for the user's terminal
    try:
        cli = make_cli("read x; echo got-$x", stdin_fd=slave)
        os.write(master, b"hello\n")
        cli.run()
    finally:
        os.close(master)
        os.close(slave)
    assert "got-hello" in cli.out.getvalue()
    assert cli._tty_saved is None  # the helper is gone and the mode restored


# --- completion ------------------------------------------------------------------------------


def test_complete_word(in_home):
    (in_home / "reports").mkdir()
    (in_home / "readme.md").write_text("x")
    (in_home / "reports" / "q1.txt").write_text("x")
    env = {"PATH": "", "HOME": str(in_home)}
    assert complete_word("cat rea", 4, 7, in_home, env) == ["readme.md "]
    assert complete_word("cat reports/", 4, 12, in_home, env) == ["reports/q1.txt "]
    assert complete_word("cat re", 4, 6, in_home, env) == ["readme.md", "reports/"]  # listed
    assert complete_word("cat zzz", 4, 7, in_home, env) == []
    assert complete_word("", 0, 0, in_home, env) == []


# --- entry -----------------------------------------------------------------------------------


@pytest.fixture
def entry(monkeypatch):
    calls = []
    monkeypatch.setattr("somaari_terminal.app.run", lambda: calls.append("gui") or 0)
    monkeypatch.setattr(
        cli_mod, "run_cli", lambda announce=False: calls.append(("cli", announce)) or 0
    )
    return calls


def test_cli_flag_starts_the_cli(entry, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    assert main_mod.main(["--cli"]) == 0
    assert entry == [("cli", False)]


def test_no_display_starts_the_cli_with_a_notice(entry, monkeypatch):
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"):
        monkeypatch.delenv(var, raising=False)
    assert main_mod.main([]) == 0
    assert entry == [("cli", True)]


def test_display_starts_the_gui(entry, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    assert main_mod.main([]) == 0
    assert entry == ["gui"]


def test_run_cli_reports_bad_config(user_config_file, capsys):
    user_config_file.write_text("ui:\n  font_size: 1\n")
    assert cli_mod.run_cli() == 2
    assert "ui.font_size" in capsys.readouterr().err


def test_cli_session_never_imports_qt(in_home):
    """A whole CLI session in a fresh interpreter: no PySide6 module is ever loaded."""
    code = (
        "import sys\n"
        "from somaari_terminal.__main__ import main\n"
        "code = main(['--cli'])\n"
        "bad = sorted(m for m in sys.modules if m.startswith('PySide6') or '.gui' in m)\n"
        "print('QT-MODULES', bad)\n"
        "sys.exit(code)\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        input="pwd\necho from-cli\nhttps://example.org\nabout\nexit\n",
        capture_output=True,
        text=True,
        env=env,
        cwd=in_home,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "from-cli" in result.stdout
    assert "QT-MODULES []" in result.stdout
