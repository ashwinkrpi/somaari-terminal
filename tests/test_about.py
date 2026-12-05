"""About section (somaari-site/common/docs/ABOUT_SPEC.md): fields, format, secrets, build stamp."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from somaari_about import load_debug_fields

from somaari_terminal import __version__, about, openers
from somaari_terminal.__main__ import main
from somaari_terminal.builtins import Action, LineKind, run_builtin
from somaari_terminal.config import AppConfig
from somaari_terminal.session import Session

REPO = Path(__file__).resolve().parents[1]
KEYS = [f["key"] for f in load_debug_fields()]
FAKE_SECRETS = {
    "TYPESAFE_API_KEY": "ts-live-0123456789abcdef0123456789abcdef",
    "ANTHROPIC_API_KEY": "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "OPENROUTER_API_KEY": "sk-or-v1-0123456789abcdef0123456789abcdef0123456789abcdef",
}


def cfg(**sections) -> AppConfig:
    return AppConfig.model_validate(sections)


def test_debug_info_has_every_field_in_order():
    info = about.debug_info(cfg())
    assert list(info) == KEYS
    assert all(info[k] not in (None, "") for k in KEYS)
    assert info["app_name"] == "somaari-terminal" and info["app_version"] == __version__
    assert info["runtime_name"] == "Python"
    assert any(d.startswith("PySide6-Essentials=") for d in info["key_dependencies"])


def test_debug_text_format():
    text = about.debug_text(cfg())
    lines = text.split("\n")
    assert text.endswith("\n") and lines[-1] == ""
    assert lines[0] == "[somaari debug info]"
    assert [ln.split(": ", 1)[0] for ln in lines[1 : 1 + len(KEYS)]] == KEYS
    assert lines[1 + len(KEYS) :] == [
        "[developer]",
        *[f"{k}: {about.load_developer()[k]}" for k in ("name", "website", "email")],
        "",
    ]
    assert text.isascii()


def test_debug_info_contains_no_secrets(monkeypatch, isolated_home):
    for key, value in FAKE_SECRETS.items():
        monkeypatch.setenv(key, value)
    # A credentialed Ollama URL and a key pasted into a model field must never show.
    config = cfg(
        generator={
            "providers": ["openrouter", "ollama"],
            "models": {"openrouter": FAKE_SECRETS["OPENROUTER_API_KEY"]},
        },
        ollama={"enabled": True, "host": "http://user:hunter2@pi.local:11434"},
    )
    outputs = [about.debug_text(config), "\n".join(about.about_lines(config))]
    for out in outputs:
        for secret in FAKE_SECRETS.values():
            assert secret not in out
        assert "hunter2" not in out and "pi.local" not in out  # names only, never URLs
        assert "[redacted]" in out


def test_about_lines_fit_80_columns(monkeypatch):
    monkeypatch.setattr(about, "KEY_PACKAGES", (*about.KEY_PACKAGES, "PyYAML", "platformdirs"))
    lines = about.about_lines(cfg())
    assert max(map(len, lines)) <= 80
    text = "\n".join(lines)
    for label in ("App:", "Key dependencies:", "AI provider:", "Name:", "Bug reports:"):
        assert label in text


def test_ai_names_default_primary_fallback_and_jev():
    assert about.ai_names(cfg()) == (
        "OpenRouter (primary), Anthropic (fallback), TypeSafe Jev (routing)",
        "openrouter/free, claude-haiku-4-5, jev-latest",
    )


def test_ai_names_ollama_only_when_enabled_and_cloud_off():
    providers = {"providers": ["ollama", "anthropic"]}
    assert about.ai_names(cfg(generator=providers, jev={"enabled": False}))[0] == (
        "Anthropic (primary)"
    )
    provider, model = about.ai_names(
        cfg(
            generator=providers,
            ollama={"enabled": True},
            router={"ai_routing": False},
            privacy={"allow_cloud": False},
        )
    )
    assert provider == "Ollama (primary), Anthropic (fallback); cloud off"
    assert model == "qwen2.5-coder:3b, claude-haiku-4-5"


def test_no_ai_configured_reports_na():
    config = cfg(generator={"providers": []}, jev={"enabled": False})
    assert about.ai_names(config) == (None, None)
    info = about.debug_info(config)
    assert info["ai_provider"] == "n/a" and info["ai_model"] == "n/a"


def write_stamp(path: Path, **data) -> Path:
    path.write_text(
        json.dumps({"version": __version__, "commit": "a1b2c3d", "date": "2026-10-16"} | data)
    )
    return path


def test_build_info_valid_stale_and_missing(tmp_path):
    stamp = tmp_path / "_build_info.json"
    assert about.build_info(stamp) == (None, None)  # running from source
    assert about.build_info(write_stamp(stamp)) == ("a1b2c3d", "2026-10-16")
    assert about.build_info(write_stamp(stamp, version="0.0.1")) == (None, None)  # stale
    assert about.build_info(write_stamp(stamp, commit="not-a-hash")) == (None, None)
    assert about.build_info(write_stamp(stamp, extra="x")) == (None, None)
    stamp.write_text("{oops")
    assert about.build_info(stamp) == (None, None)


def test_debug_info_uses_build_stamp_or_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(about, "BUILD_INFO", tmp_path / "none.json")
    info = about.debug_info(cfg())
    assert (info["build_commit"], info["build_date"]) == ("dev", "unknown")
    monkeypatch.setattr(about, "BUILD_INFO", write_stamp(tmp_path / "stamp.json"))
    info = about.debug_info(cfg())
    assert (info["build_commit"], info["build_date"]) == ("a1b2c3d", "2026-10-16")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_stamp_build_script(tmp_path):
    package = tmp_path / "src" / "somaari_terminal"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('__version__ = "2.3.4"\n')
    script = [sys.executable, str(REPO / "scripts" / "stamp_build.py"), str(tmp_path)]
    res = subprocess.run(script, capture_output=True, text=True, check=True)  # noqa: S603
    assert "not a git checkout" in res.stdout
    assert not (package / "_build_info.json").exists()

    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "init")
    subprocess.run(script, capture_output=True, text=True, check=True)  # noqa: S603
    data = json.loads((package / "_build_info.json").read_text())
    assert data["version"] == "2.3.4"
    assert data["commit"] == git(tmp_path, "rev-parse", "--short=12", "HEAD")
    assert about.BuildStamp.model_validate(data)


def test_build_stamp_is_git_ignored():
    res = subprocess.run(  # noqa: S603
        ["git", "check-ignore", "-q", "src/somaari_terminal/_build_info.json"],  # noqa: S607
        cwd=REPO,
    )
    assert res.returncode == 0


# --- CLI and builtin -------------------------------------------------------------------------


def test_cli_about_prints_block(capsys):
    assert main(["--about"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"somaari-terminal {__version__}\n")
    assert "Debug info" in out and max(map(len, out.splitlines())) <= 80


def test_cli_about_copy_uses_clipboard_tool(monkeypatch, capsys):
    copied = []
    monkeypatch.setattr(openers, "copy_to_clipboard", lambda text: copied.append(text) or "xclip")
    assert main(["--about", "--copy"]) == 0
    assert copied and copied[0].startswith("[somaari debug info]\n")
    assert capsys.readouterr().out == "Debug info copied to the clipboard (xclip).\n"


def test_cli_about_copy_without_tool_prints_text_and_note(monkeypatch, capsys):
    monkeypatch.setattr(openers, "copy_to_clipboard", lambda text: None)
    assert main(["--about", "--copy"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("[somaari debug info]\n")
    assert "No clipboard tool found" in out.splitlines()[-1]


def test_cli_copy_needs_about(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--copy"])
    assert exc.value.code == 2


def test_about_builtin(tmp_path):
    session = Session(tmp_path, {"HOME": str(tmp_path)})
    res = run_builtin("about", session)
    assert res.lines[0] == (f"somaari-terminal {__version__}", LineKind.SYSTEM)
    assert res.action is Action.NONE

    res = run_builtin("about copy", session)
    assert res.action is Action.COPY
    assert res.clipboard.startswith("[somaari debug info]\n")

    res = run_builtin("about me", session)
    assert res.lines == [("about: usage: about [copy]", LineKind.STDERR)]


# --- Clipboard tools -------------------------------------------------------------------------


def test_copy_to_clipboard_picks_a_usable_tool(monkeypatch):
    runs = []
    monkeypatch.setattr(openers.subprocess, "run", lambda argv, **kw: runs.append((argv, kw)))
    which = {"wl-copy": "/usr/bin/wl-copy", "xclip": "/usr/bin/xclip"}.get
    # No Wayland: wl-copy is skipped even though installed.
    assert openers.copy_to_clipboard("hi", {"DISPLAY": ":0"}, which) == "xclip"
    assert runs[0][0] == ["/usr/bin/xclip", "-selection", "clipboard"]
    assert runs[0][1]["input"] == b"hi"
    assert openers.copy_to_clipboard("hi", {"WAYLAND_DISPLAY": "w-0"}, which) == "wl-copy"


def test_copy_to_clipboard_none_without_display_or_on_failure(monkeypatch):
    def fail(argv, **kw):
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(openers.subprocess, "run", fail)
    which = {"xclip": "/usr/bin/xclip"}.get
    assert openers.copy_to_clipboard("hi", {}, which) is None  # SSH session: no DISPLAY
    assert openers.copy_to_clipboard("hi", {"DISPLAY": ":0"}, which) is None  # xclip failed


def test_about_copy_over_ssh_uses_osc52(monkeypatch, capsys):
    """No clipboard tool, but a terminal: the debug info goes out as an OSC 52 escape."""
    import base64
    import sys

    from somaari_terminal.__main__ import main

    monkeypatch.setattr(openers, "copy_to_clipboard", lambda text: None)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert main(["--about", "--copy"]) == 0
    out = capsys.readouterr().out
    payload = out.split("\x1b]52;c;")[1].split("\x07")[0]
    assert "app_name: somaari-terminal" in base64.b64decode(payload).decode()
    assert "OSC 52" in out
