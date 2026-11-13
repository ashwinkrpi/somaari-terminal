"""install.sh / run.sh / uninstall.sh in a throwaway copy of the repo with a temporary HOME.

install.sh runs with --skip-pip against a symlink to this checkout's .venv, so no network is
used. The copy lives under a folder with a space to exercise Exec quoting in the .desktop file.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from somaari_terminal.config import load_config
from somaari_terminal.envfile import PRIVATE_ENV_KEYS

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = ["install.sh", "run.sh", "uninstall.sh"]


@pytest.fixture
def fake_repo(tmp_path):
    repo = tmp_path / "my repo"
    (repo / "config").mkdir(parents=True)
    (repo / "assets").mkdir()
    for name in SCRIPTS:
        shutil.copy2(REPO / name, repo / name)
    shutil.copy2(REPO / "config" / "default.yaml", repo / "config" / "default.yaml")
    shutil.copy2(REPO / ".env.example", repo / ".env.example")
    shutil.copy2(REPO / "assets" / "somaari-terminal.svg", repo / "assets" / "somaari-terminal.svg")
    (repo / ".venv").symlink_to(REPO / ".venv")
    return repo


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "script-home"
    h.mkdir()
    return h


def run_script(repo: Path, home: Path, *args: str, stdin: str | None = None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
    env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
    for key in PRIVATE_ENV_KEYS:
        env.pop(key, None)
    return subprocess.run(  # noqa: S603 - fixed script paths from this repo
        ["bash", str(repo / args[0]), *args[1:]],  # noqa: S607
        cwd=home,
        env=env,
        input=stdin if stdin is not None else "",
        capture_output=True,
        text=True,
        timeout=120,
    )


def desktop_file(home: Path) -> Path:
    return home / ".local" / "share" / "applications" / "somaari-terminal.desktop"


def test_scripts_parse_and_never_use_sudo():
    for name in SCRIPTS:
        path = REPO / name
        assert os.access(path, os.X_OK), f"{name} is not executable"
        subprocess.run(["bash", "-n", str(path)], check=True)  # noqa: S603, S607
        code = [ln for ln in path.read_text().splitlines() if not ln.lstrip().startswith("#")]
        assert not any("sudo" in ln for ln in code), f"{name} mentions sudo outside comments"


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_shellcheck_clean():
    subprocess.run(["shellcheck", *(str(REPO / n) for n in SCRIPTS)], check=True)  # noqa: S603, S607


def test_install_sets_up_home(fake_repo, home):
    result = run_script(fake_repo, home, "install.sh", "--skip-pip")
    assert result.returncode == 0, result.stderr

    entry = desktop_file(home).read_text()
    assert f'Exec="{fake_repo}/run.sh"\n' in entry  # path has a space -> quoted
    assert f"Icon={fake_repo}/assets/somaari-terminal.svg\n" in entry
    assert "Name=somaari-terminal\n" in entry
    assert "Categories=System;Utility;TerminalEmulator;\n" in entry
    assert str(home) not in entry.replace(str(fake_repo), "")

    config_dir = home / ".config" / "somaari-terminal"
    data_dir = home / ".local" / "share" / "somaari-terminal"
    assert (data_dir / "logs").is_dir() and (data_dir / "history").is_dir()

    # The user config shows every option but overrides nothing.
    user_config = config_dir / "config.yaml"
    lines = user_config.read_text().splitlines()
    assert lines and all(ln.startswith("#") for ln in lines)
    assert "#   ai_routing: true          # false = deterministic routing only (no Jev)" in lines
    default = fake_repo / "config" / "default.yaml"
    assert load_config(default, user_config) == load_config(default, home / "none.yaml")

    env_file = fake_repo / ".env"
    assert env_file.read_text() == (fake_repo / ".env.example").read_text()
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600

    out = result.stdout
    assert "keys empty : " + " ".join(sorted(PRIVATE_ENV_KEYS)) in out
    assert "somaari-terminal installed." in out


def test_install_is_idempotent_and_keeps_user_files(fake_repo, home):
    assert run_script(fake_repo, home, "install.sh", "--skip-pip").returncode == 0
    user_config = home / ".config" / "somaari-terminal" / "config.yaml"
    user_config.write_text("ui:\n  font_size: 14\n")
    env_file = fake_repo / ".env"
    env_file.write_text("TYPESAFE_API_KEY=do-not-print-me\n")

    result = run_script(fake_repo, home, "install.sh", "--skip-pip")
    assert result.returncode == 0, result.stderr
    assert user_config.read_text() == "ui:\n  font_size: 14\n"
    assert env_file.read_text() == "TYPESAFE_API_KEY=do-not-print-me\n"
    assert "do-not-print-me" not in result.stdout + result.stderr
    assert "keys empty : ANTHROPIC_API_KEY OPENROUTER_API_KEY" in result.stdout
    assert "Kept your existing" in result.stdout


def test_install_moves_folders_and_menu_entry_from_old_name(fake_repo, home):
    old_config = home / ".config" / "somaari-ai"
    old_data = home / ".local" / "share" / "somaari-ai"
    old_config.mkdir(parents=True)
    (old_config / "config.yaml").write_text("ui:\n  font_size: 14\n")
    (old_data / "history").mkdir(parents=True)
    (old_data / "history" / "h.txt").write_text("ls\n")
    old_entry = home / ".local" / "share" / "applications" / "somaari-ai.desktop"
    old_entry.parent.mkdir(parents=True)
    old_entry.write_text("[Desktop Entry]\nX-Somaari-AI-Installer=install.sh\n")

    result = run_script(fake_repo, home, "install.sh", "--skip-pip")

    assert result.returncode == 0, result.stderr
    assert not old_config.exists() and not old_data.exists() and not old_entry.exists()
    new_config = home / ".config" / "somaari-terminal" / "config.yaml"
    assert new_config.read_text() == "ui:\n  font_size: 14\n"
    assert (home / ".local" / "share" / "somaari-terminal" / "history" / "h.txt").is_file()
    assert desktop_file(home).is_file()


def test_install_keeps_foreign_old_menu_entry(fake_repo, home):
    old_entry = home / ".local" / "share" / "applications" / "somaari-ai.desktop"
    old_entry.parent.mkdir(parents=True)
    old_entry.write_text("[Desktop Entry]\nName=someone else's\n")
    assert run_script(fake_repo, home, "install.sh", "--skip-pip").returncode == 0
    assert old_entry.is_file()


def test_uninstall_removes_old_and_new_menu_entries(fake_repo, home):
    assert run_script(fake_repo, home, "install.sh", "--skip-pip").returncode == 0
    old_entry = home / ".local" / "share" / "applications" / "somaari-ai.desktop"
    old_entry.write_text("[Desktop Entry]\nX-Somaari-AI-Installer=install.sh\n")
    result = run_script(fake_repo, home, "uninstall.sh", "--keep-data")
    assert result.returncode == 0, result.stderr
    assert not old_entry.exists() and not desktop_file(home).exists()


def test_install_warns_about_open_env_permissions(fake_repo, home):
    env_file = fake_repo / ".env"
    env_file.write_text("")
    env_file.chmod(0o644)
    result = run_script(fake_repo, home, "install.sh", "--skip-pip")
    assert result.returncode == 0
    assert "WARNING" in result.stdout and "mode 644" in result.stdout
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o644  # warned, not changed


def test_install_rejects_unknown_option(fake_repo, home):
    result = run_script(fake_repo, home, "install.sh", "--bogus")
    assert result.returncode == 2
    assert not desktop_file(home).exists()


def test_uninstall_keep_data_then_yes(fake_repo, home):
    assert run_script(fake_repo, home, "install.sh", "--skip-pip").returncode == 0
    config_dir = home / ".config" / "somaari-terminal"
    data_dir = home / ".local" / "share" / "somaari-terminal"
    sibling = home / ".config" / "other-app"
    sibling.mkdir()

    result = run_script(fake_repo, home, "uninstall.sh", "--keep-data")
    assert result.returncode == 0, result.stderr
    assert not desktop_file(home).exists()
    assert config_dir.is_dir() and data_dir.is_dir()

    result = run_script(fake_repo, home, "uninstall.sh", "--yes")
    assert result.returncode == 0, result.stderr
    assert not config_dir.exists() and not data_dir.exists()
    assert sibling.is_dir()
    assert (fake_repo / ".env").is_file() and (fake_repo / ".venv").exists()


def test_uninstall_without_terminal_keeps_data(fake_repo, home):
    assert run_script(fake_repo, home, "install.sh", "--skip-pip").returncode == 0
    result = run_script(fake_repo, home, "uninstall.sh", stdin="y\n")  # not a tty: never asks
    assert result.returncode == 0
    assert (home / ".config" / "somaari-terminal").is_dir()
    assert "Kept" in result.stdout


def test_uninstall_leaves_foreign_desktop_file(fake_repo, home):
    entry = desktop_file(home)
    entry.parent.mkdir(parents=True)
    entry.write_text("[Desktop Entry]\nName=someone else's\n")
    result = run_script(fake_repo, home, "uninstall.sh", "--keep-data")
    assert result.returncode == 0
    assert entry.is_file()
    assert "not written by install.sh" in result.stdout


def bin_link(home: Path) -> Path:
    return home / ".local" / "bin" / "somaari-terminal"


def test_install_links_command_and_uninstall_removes_it(fake_repo, home):
    result = run_script(fake_repo, home, "install.sh", "--skip-pip")
    assert result.returncode == 0, result.stderr
    link = bin_link(home)
    assert link.is_symlink() and os.readlink(link) == str(fake_repo / "run.sh")
    assert "command    : somaari-terminal   (or somaari-terminal --cli" in result.stdout

    # Re-running keeps one link; the link starts the app (run.sh resolves the checkout).
    assert run_script(fake_repo, home, "install.sh", "--skip-pip").returncode == 0
    run = subprocess.run(  # noqa: S603 - the link install.sh just made
        [str(link), "--version"], capture_output=True, text=True, timeout=60, check=False
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("somaari-terminal ")

    result = run_script(fake_repo, home, "uninstall.sh", "--keep-data")
    assert result.returncode == 0, result.stderr
    assert not link.is_symlink() and "Removed " + str(link) in result.stdout


def test_install_replaces_link_from_older_checkout(fake_repo, home, tmp_path):
    link = bin_link(home)
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "old checkout" / "run.sh")
    assert run_script(fake_repo, home, "install.sh", "--skip-pip").returncode == 0
    assert os.readlink(link) == str(fake_repo / "run.sh")


def test_install_and_uninstall_leave_foreign_command_alone(fake_repo, home):
    link = bin_link(home)
    link.parent.mkdir(parents=True)
    link.write_text("#!/bin/sh\necho someone else's\n")
    result = run_script(fake_repo, home, "install.sh", "--skip-pip")
    assert result.returncode == 0, result.stderr
    assert "Left " + str(link) + " alone" in result.stdout
    assert "command    : " + str(fake_repo / "run.sh") in result.stdout

    result = run_script(fake_repo, home, "uninstall.sh", "--keep-data")
    assert result.returncode == 0, result.stderr
    assert link.read_text() == "#!/bin/sh\necho someone else's\n"


def test_install_notes_bin_dir_missing_from_path(fake_repo, home):
    result = run_script(fake_repo, home, "install.sh", "--skip-pip")
    assert result.returncode == 0, result.stderr
    # The temp HOME's ~/.local/bin is never on the test PATH.
    assert "is not on your PATH yet" in result.stdout


def test_run_sh_passes_args(home):
    result = run_script(REPO, home, "run.sh", "--version")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().startswith("somaari-terminal ")


def test_run_sh_without_venv(fake_repo, home):
    (fake_repo / ".venv").unlink()
    result = run_script(fake_repo, home, "run.sh", "--version")
    assert result.returncode == 1
    assert "install.sh" in result.stderr


def test_screenshots_script_renders_every_image(tmp_path):
    """Offscreen, with its own throwaway HOME and fake AI: no real keys reach it."""
    env = {k: v for k, v in os.environ.items() if k not in PRIVATE_ENV_KEYS}
    out = tmp_path / "shots"
    result = subprocess.run(  # noqa: S603 - fixed script path from this repo
        [str(REPO / ".venv/bin/python"), str(REPO / "scripts/screenshots.py"), "--out", str(out)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    names = {p.name for p in out.glob("*.png")}
    guide = (REPO / "docs/GUIDE.md").read_text(encoding="utf-8")
    assert names and all(f"images/{n}" in guide for n in names)
    assert all(p.stat().st_size > 5000 for p in out.glob("*.png"))  # not blank
