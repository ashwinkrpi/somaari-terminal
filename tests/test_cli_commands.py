"""CLI-only commands (cli_commands.py): fav, !N, config, status, GUI-only words, help."""

from __future__ import annotations

import json

import pytest
from cli_fakes import make_cli, run_cli
from jev_fakes import TEST_KEY

from somaari_terminal import cli_commands, config
from somaari_terminal.config import (
    SETTINGS_KEYS,
    AppConfig,
    format_value,
    get_config,
    parse_value,
)
from somaari_terminal.favourites import FAVOURITES_FILE, Favourites


@pytest.fixture(autouse=True)
def in_home(isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    return isolated_home


def fav_file(home):
    return home / ".local" / "share" / "somaari-terminal" / FAVOURITES_FILE


def saved(home) -> list[dict]:
    return json.loads(fav_file(home).read_text())


# --- history recall --------------------------------------------------------------------------


def test_bang_n_puts_the_entry_on_the_line_and_runs_nothing(in_home):
    cli = make_cli("echo one", "pwd", "!1")
    started = []
    cli.start_command = started.append
    cli.run()
    assert started == ["echo one"]  # !1 did not run it again
    assert cli.reader.prefills[-1] == "echo one"  # it is on the line to edit or send
    assert "!1" not in cli.reader.history


def test_bang_n_out_of_range():
    _, out = run_cli("pwd", "!7")
    assert "!7: no such history entry (see `history`)" in out


def test_recalled_command_still_goes_through_the_policy(in_home):
    (in_home / "scratch").mkdir()
    # declined once; recalled with !1 and sent again → asked again, not run directly
    cli = make_cli("rm -rf scratch", "n", "", "!1", "rm -rf scratch", "n")
    started = []
    cli.start_command = started.append
    cli.run()
    assert started == [] and len(cli.reader.asked) == 2


# --- favourites ------------------------------------------------------------------------------


def test_fav_empty_list():
    _, out = run_cli("fav")
    assert "no favourites yet" in out


def test_fav_add_the_last_command_and_list(in_home):
    _, out = run_cli("echo keep-me", "fav add", "fav add --name Disk df -h /", "fav")
    assert "added favourite 1: echo keep-me" in out
    assert "added favourite 2: Disk" in out
    assert "1) echo keep-me\n2) Disk — df -h /\n" in out
    assert saved(in_home) == [
        {"name": "", "command": "echo keep-me"},
        {"name": "Disk", "command": "df -h /"},
    ]


def test_fav_add_keeps_the_command_text_exactly(in_home):
    run_cli("""fav add --name "My logs" grep -i 'a  b' *.log | head""")
    assert saved(in_home) == [{"name": "My logs", "command": "grep -i 'a  b' *.log | head"}]


def test_fav_add_with_nothing_run_yet():
    _, out = run_cli("fav add")
    assert "fav add: no command has run yet" in out


def test_fav_add_errors_use_the_store_messages(in_home):
    _, out = run_cli("fav add ls", "fav add ls", "fav add export TOKEN=ghp_" + "a" * 36)
    assert "fav: that command is already a favourite" in out
    assert "fav: it looks like it contains a secret — not saved" in out
    assert "ghp_" not in fav_file(in_home).read_text()


def test_fav_run_inserts_by_number_or_name_and_never_runs(in_home):
    cli = make_cli("fav add --name Disk df -h /", "fav run 1", "", "fav run disk", "")
    started = []
    cli.start_command = started.append
    cli.run()
    assert cli.reader.prefills[2] == "df -h /" and cli.reader.prefills[4] == "df -h /"
    assert started == []


def test_fav_run_unknown():
    _, out = run_cli("fav add ls", "fav run 5", "fav run nope")
    assert "fav: no favourite 5 (there are 1)" in out
    assert "fav: no favourite named 'nope'" in out


def test_fav_rm_asks_first(in_home):
    cli, out = run_cli("fav add ls", "fav add pwd", "fav rm 1", "n", "fav rm 1", "y", "fav")
    assert cli.reader.asked == ["Remove favourite “ls”? [y/N] "] * 2
    assert "kept" in out and "removed" in out
    assert saved(in_home) == [{"name": "", "command": "pwd"}]


def test_fav_mv_and_rename(in_home):
    _, out = run_cli(
        "fav add ls", "fav add pwd", "fav mv 2 up", "fav mv 1 up", "fav rename 1 Where am I"
    )
    assert "already at the top" in out
    assert "favourite 1: Where am I" in out
    assert saved(in_home) == [
        {"name": "Where am I", "command": "pwd"},
        {"name": "", "command": "ls"},
    ]


def test_fav_usage_on_bad_arguments():
    _, out = run_cli("fav rm", "fav mv 1 sideways", "fav frobnicate")
    assert out.count("fav rm N") == 3


def test_favourites_are_shared_with_the_window(in_home):
    """One file for both front ends: the side panel's store reads what the CLI wrote, and the
    CLI lists what the window's store wrote (data layer only, no window)."""
    run_cli("fav add --name Disk df -h /")
    gui_store = Favourites(fav_file(in_home))
    assert [(f.name, f.command) for f in gui_store.load()] == [("Disk", "df -h /")]
    gui_store.add("uptime", "Up")
    gui_store.save(*gui_store.snapshot())
    _, out = run_cli("fav")
    assert "1) Disk — df -h /\n2) Up — uptime\n" in out


# --- settings --------------------------------------------------------------------------------


def test_config_lists_the_dialog_settings():
    _, out = run_cli("config")
    for key in SETTINGS_KEYS:
        assert f"{key} " in out
    assert "ui.timestamps" in out and "false" in out
    assert "config set KEY VALUE" in out


def test_config_get():
    _, out = run_cli("config get ui.timestamps", "config get search.engine", "config get no.such")
    assert "ui.timestamps = false" in out
    assert "search.engine = duckduckgo" in out
    assert "config: unknown key no.such" in out


def test_config_set_saves_and_applies_at_once(in_home, user_config_file):
    cli, out = run_cli("config set ui.timestamps true", "pwd")
    assert "ui.timestamps = true" in out and "settings saved to ~/.config/" in out
    assert "timestamps: true" in user_config_file.read_text()
    assert cli.reader.prompts[0] == "somaari ~ $ "
    assert cli.reader.prompts[1].startswith("[")  # the very next prompt has the time
    assert get_config().ui.timestamps is True


def test_config_set_rejects_bad_values_and_unknown_keys(user_config_file):
    _, out = run_cli(
        "config set privacy.output_chars lots", "config set ui.nope 1", "config set ui.timestamps"
    )
    assert "privacy.output_chars" in out and "invalid settings" in out
    assert "config: unknown key ui.nope" in out
    assert "config set KEY VALUE" in out  # usage
    assert not user_config_file.exists()  # nothing was written


def test_config_set_takes_lists_and_null():
    cli, out = run_cli(
        "config set generator.providers [anthropic, openrouter]",
        "config set router.act_threshold 0.9",
        "config set router.act_threshold null",
    )
    assert cli.config.generator.providers == ["anthropic", "openrouter"]
    assert cli.config.router.act_threshold is None
    assert "generator.providers = [anthropic, openrouter]" in out


def test_config_set_rebuilds_the_ai_clients():
    cli = make_cli("config set jev.enabled false")
    old = cli.ctl.jev
    cli.run()
    assert cli.ctl.jev is not old and old in cli.ctl.retired


def test_value_round_trip():
    for value in (True, False, None, 0.85, 400, "duckduckgo", ["openrouter", "anthropic"], []):
        assert parse_value(format_value(value)) == value
    assert format_value("") == '""' and parse_value('""') == ""


def test_config_edit_prefers_visual(monkeypatch, user_config_file):
    cli = make_cli("config edit", stdin_fd=99, env={"VISUAL": "true -x", "EDITOR": "false"})
    seen = []
    monkeypatch.setattr(cli, "run_on_tty", lambda argv: seen.append(argv) or 0)
    cli.run()
    assert seen == [["true", "-x", str(user_config_file)]]


def test_config_edit_needs_a_terminal():
    _, out = run_cli("config edit")
    assert "config edit needs an interactive terminal" in out


def edit_cli(monkeypatch, new_text):
    # `true` is found on PATH but never really run: run_on_tty is replaced below.
    cli = make_cli("config edit", stdin_fd=99, env={"EDITOR": "true"})
    seen = []

    def fake_editor(argv):
        seen.append(argv)
        path = config.app_paths().config_file
        path.write_text(new_text)
        return 0

    monkeypatch.setattr(cli, "run_on_tty", fake_editor)
    cli.run()
    return cli, seen


def test_config_edit_applies_a_good_edit(monkeypatch, user_config_file):
    cli, seen = edit_cli(monkeypatch, "ui:\n  timestamps: true\n")
    assert seen == [["true", str(user_config_file)]]
    assert cli.config.ui.timestamps is True
    assert "settings saved to" in cli.out.getvalue()


def test_config_edit_keeps_the_old_file_on_a_bad_edit(monkeypatch, user_config_file):
    user_config_file.write_text("ui:\n  timestamps: true\n")
    get_config.cache_clear()
    cli, _ = edit_cli(monkeypatch, "ui:\n  font_size: 1\n")
    out = cli.out.getvalue()
    assert "ui.font_size" in out and "not saved — the old file was kept" in out
    assert user_config_file.read_text() == "ui:\n  timestamps: true\n"


def test_config_edit_bad_new_file_is_removed(monkeypatch, user_config_file):
    cli, _ = edit_cli(monkeypatch, "ui: [oops\n")
    assert "not saved — the old file was kept" in cli.out.getvalue()
    assert not user_config_file.exists()


def test_config_edit_without_an_editor(monkeypatch):
    monkeypatch.setattr(cli_commands, "FALLBACK_EDITORS", ())
    cli = make_cli("config edit", stdin_fd=99, env={"EDITOR": "no-such-editor-xyz"})
    monkeypatch.setattr(cli, "run_on_tty", lambda argv: pytest.fail("started an editor"))
    cli.run()
    assert "no editor found" in cli.out.getvalue()


# --- status ----------------------------------------------------------------------------------


def test_status_without_keys():
    _, out = run_cli("status")
    assert "AI: Jev offline\nGenerator: none available\nOllama: off\nFolder: ~\n" in out


def test_status_with_a_key(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-" + "k" * 24)
    _, out = run_cli("status")
    assert "AI: Jev ready\nGenerator: ready\n" in out


def test_status_notices_a_key_added_or_removed(monkeypatch):
    cli = make_cli("status", "status")
    cli.ctl.start()
    cli.handle("status")
    monkeypatch.setenv("TYPESAFE_API_KEY", TEST_KEY)
    cli.handle("status")
    monkeypatch.delenv("TYPESAFE_API_KEY")
    cli.handle("status")
    lines = [line for line in cli.out.getvalue().splitlines() if line.startswith("AI: ")]
    assert lines == ["AI: Jev offline", "AI: Jev ready", "AI: Jev offline"]


def test_status_jev_switched_off():
    cfg = AppConfig.model_validate({"router": {"ai_routing": False}})
    _, out = run_cli("status", cfg=cfg)
    assert "AI: Jev off\n" in out


def test_status_probes_ollama_only_when_enabled():
    cli = make_cli()
    cli.ctl.generator.ollama_status = lambda: pytest.fail("Ollama is off: never contacted")
    cli.ctl.start()
    cli.handle("status")
    assert "Ollama: off" in cli.out.getvalue()

    cfg = AppConfig.model_validate({"ollama": {"enabled": True}})
    on = make_cli(cfg=cfg)
    calls = []
    on.ctl.generator.ollama_status = lambda: calls.append(1) or (False, "Ollama not running")
    on.ctl.start()
    assert calls == []  # nothing at startup or while idle
    on.handle("status")
    assert calls == [1] and "Ollama not running" in on.out.getvalue()


# --- GUI-only words and help -----------------------------------------------------------------


@pytest.mark.parametrize("word", ["settings", "panel", "favourites", "theme"])
def test_gui_only_words_say_so(word):
    cli = make_cli(word)
    cli.start_command = lambda command: pytest.fail("ran")
    cli.run()
    assert "GUI only — " in cli.out.getvalue()


def test_gui_only_word_with_arguments_is_an_ordinary_request():
    cli = make_cli("theme park opening hours")
    cli.ctl.start()
    assert cli.local_command("theme park opening hours") is None


def test_help_lists_only_what_works_here():
    _, out = run_cli("help")
    assert "Command-line mode only:" in out and "fav " in out and "config " in out
    for gui_thing in ("Alt+", "F1", "F6", "Ctrl+B", "side panel", "Settings", "separate terminal"):
        assert gui_thing not in out


def test_gui_help_is_unchanged():
    from somaari_terminal.builtins import HELP_TEXT, run_builtin
    from somaari_terminal.session import Session

    result = run_builtin("help", Session.create(), [])
    assert [text for text, _ in result.lines] == HELP_TEXT.splitlines()
    assert result.is_help


def test_about_prints_cleanly():
    _, out = run_cli("about")
    assert "somaari-terminal" in out and "Version" in out
    assert "button" not in out.lower() and "Alt+" not in out
