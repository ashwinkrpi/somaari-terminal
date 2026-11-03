import stat
import threading

import pytest

from somaari_terminal import shell_history as sh
from somaari_terminal.shell_history import Format, HistoryFile

SECRET = "sk-or-v1-" + "a1B2" * 10
HOOK = (
    "https://api.cloudflare.com/client/v4/pages/webhooks/deploy_hooks/"
    "ae2e4265-67e8-4532-a462-e5567530fa0c"
)


# --- locating ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("shell", "name", "fmt"),
    [
        ("zsh", ".zsh_history", Format.ZSH),
        ("bash", ".bash_history", Format.BASH),
        ("tcsh", ".history", Format.CSH),
        ("ksh", ".sh_history", Format.KSH),
        ("mksh", ".mksh_history", Format.KSH),
    ],
)
def test_default_file_per_shell(isolated_home, shell, name, fmt):
    hf = sh.locate("", {}, login=shell)
    assert hf == HistoryFile(isolated_home / name, shell, fmt)


def test_fish_default_follows_xdg_data_home(isolated_home):
    hf = sh.locate("", {"XDG_DATA_HOME": str(isolated_home / "data")}, login="fish")
    assert hf is not None and hf.path == isolated_home / "data" / "fish" / "fish_history"
    assert hf.format is Format.FISH


def test_zsh_uses_existing_histfile_name_and_zdotdir(isolated_home):
    (isolated_home / ".histfile").write_text("ls\n")
    assert sh.locate("", {}, login="zsh").path == isolated_home / ".histfile"
    zdot = isolated_home / ".config" / "zsh"
    zdot.mkdir(parents=True)
    hf = sh.locate("", {"ZDOTDIR": str(zdot)}, login="zsh")
    assert hf.path == zdot / ".zsh_history"


def test_histfile_from_rc_file_last_one_wins(isolated_home):
    (isolated_home / ".zshrc").write_text(
        'HISTFILE=~/old_history\n# HISTFILE=~/commented\nexport HISTFILE="$HOME/.cache/zsh_hist"\n'
    )
    assert sh.locate("", {}, login="zsh").path == isolated_home / ".cache" / "zsh_hist"


def test_histfile_with_default_expansion(isolated_home):
    (isolated_home / ".zshrc").write_text("HISTFILE=${ZDOTDIR:-$HOME}/.zhist\n")
    assert sh.locate("", {}, login="zsh").path == isolated_home / ".zhist"


def test_rc_histfile_with_unknown_variable_is_ignored(isolated_home):
    (isolated_home / ".bashrc").write_text("HISTFILE=$NOPE/hist\n")
    assert sh.locate("", {}, login="bash").path == isolated_home / ".bash_history"


def test_csh_histfile_from_rc(isolated_home):
    (isolated_home / ".tcshrc").write_text("set histfile = ~/.tcsh_hist\n")
    assert sh.locate("", {}, login="tcsh").path == isolated_home / ".tcsh_hist"


def test_env_histfile_beats_rc_and_config_beats_env(isolated_home):
    (isolated_home / ".bashrc").write_text("HISTFILE=~/from_rc\n")
    env = {"HISTFILE": str(isolated_home / "from_env")}
    assert sh.locate("", env, login="bash").path == isolated_home / "from_env"
    assert sh.locate("~/from_cfg", env, login="bash").path == isolated_home / "from_cfg"


def test_format_sniffed_from_file_content(isolated_home):
    path = isolated_home / "hist"
    path.write_bytes(b": 1700000000:0;ls\n")
    assert sh.locate(str(path), {}, login="bash").format is Format.ZSH
    path.write_bytes(b"- cmd: ls\n  when: 1700000000\n")
    assert sh.locate(str(path), {}, login="bash").format is Format.FISH


def test_sh_without_history_file_has_none(isolated_home):
    assert sh.locate("", {}, login="dash") is None
    (isolated_home / ".bash_history").write_text("ls\n")
    assert sh.locate("", {}, login="dash").path == isolated_home / ".bash_history"


def test_login_shell_from_passwd_or_env(monkeypatch):
    class Entry:
        pw_shell = "/usr/bin/zsh"

    monkeypatch.setattr(sh.pwd, "getpwuid", lambda uid: Entry())
    assert sh.login_shell({"SHELL": "/bin/bash"}) == "zsh"
    Entry.pw_shell = ""
    assert sh.login_shell({"SHELL": "/usr/bin/fish"}) == "fish"
    assert sh.login_shell({}) == "bash"


# --- reading -----------------------------------------------------------------------------------


def test_zsh_extended_plain_multiline_and_metafied():
    data = (
        b": 1700000000:0;ls -la\n"
        b"plain line\n"
        b": 1700000001:0;for x in a b\\\n"
        b"do echo $x\\\n"
        b"done\n" + sh._metafy("echo ✓".encode()) + b"\n"  # ✓ is e2 9c 93: two meta bytes
    )
    assert sh.parse(data, Format.ZSH) == [
        "ls -la",
        "plain line",
        "for x in a b do echo $x done",
        "echo ✓",
    ]


def test_zsh_metafy_round_trip():
    raw = "echo ł Ģ ✓".encode()
    assert 0x83 in sh._metafy(raw)
    assert sh._unmetafy(sh._metafy(raw)) == raw


def test_bash_timestamps_skipped():
    data = b"#1700000000\nls\n#1700000001\ngit status\n\n"
    assert sh.parse(data, Format.BASH) == ["ls", "git status"]


def test_fish_entries_unescaped():
    data = b"- cmd: ls\n  when: 1\n- cmd: echo a\\\\b\\nc\n  when: 2\n  paths:\n    - x\n"
    assert sh.parse(data, Format.FISH) == ["ls", "echo a\\b c"]


def test_csh_timestamps_skipped():
    assert sh.parse(b"#+1700000000\nls\n#+1700000001\npwd\n", Format.CSH) == ["ls", "pwd"]


def test_ksh_binary_best_effort():
    ksh93 = b"\x81\x01ls -la\n\x00pwd\n"
    assert sh.parse(ksh93, Format.KSH) == ["ls -la", "pwd"]
    mksh = b"\xab\xcd\xff\x00\x00\x00\x01ls\x00\xff\x00\x00\x00\x02uptime\x00"
    assert sh.parse(mksh, Format.KSH) == ["ls", "uptime"]


def test_read_entries_newest_limit_and_missing(tmp_path):
    hf = HistoryFile(tmp_path / ".bash_history", "bash", Format.BASH)
    assert sh.read_entries(hf, 10) == []
    hf.path.write_text("".join(f"cmd {i}\n" for i in range(20)))
    assert sh.read_entries(hf, 3) == ["cmd 17", "cmd 18", "cmd 19"]
    assert sh.read_entries(hf, 0) == []


def test_read_entries_only_reads_the_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "MAX_READ_BYTES", 20)
    hf = HistoryFile(tmp_path / "h", "bash", Format.BASH)
    hf.path.write_text("first-long-command\nsecond\nthird\n")
    assert sh.read_entries(hf, 10) == ["second", "third"]


# --- writing -----------------------------------------------------------------------------------


def test_append_zsh_matches_extended_format(tmp_path):
    hf = HistoryFile(tmp_path / ".zsh_history", "zsh", Format.ZSH)
    hf.path.write_bytes(b": 1700000000:0;ls\n")
    assert sh.append(hf, "git status", now=1700000005)
    assert hf.path.read_bytes().endswith(b": 1700000005:0;git status\n")
    assert sh.read_entries(hf, 10) == ["ls", "git status"]


def test_append_zsh_plain_file_stays_plain_and_metafies(tmp_path):
    hf = HistoryFile(tmp_path / ".zsh_history", "zsh", Format.ZSH)
    hf.path.write_bytes(b"ls\n")
    sh.append(hf, "echo ✓", now=1)
    assert hf.path.read_bytes() == b"ls\n" + sh._metafy("echo ✓\n".encode())
    assert b"\x83" in hf.path.read_bytes()
    assert sh.read_entries(hf, 10) == ["ls", "echo ✓"]


def test_append_bash_keeps_timestamps_when_file_has_them(tmp_path):
    hf = HistoryFile(tmp_path / ".bash_history", "bash", Format.BASH)
    sh.append(hf, "ls", now=1700000000)
    assert hf.path.read_text() == "ls\n"
    assert stat.S_IMODE(hf.path.stat().st_mode) == 0o600
    hf.path.write_text("#1700000000\nls\n")
    sh.append(hf, "pwd", now=1700000009)
    assert hf.path.read_text() == "#1700000000\nls\n#1700000009\npwd\n"


def test_append_fish_and_csh(tmp_path):
    fish = HistoryFile(tmp_path / "fish_history", "fish", Format.FISH)
    sh.append(fish, "echo a\\b", now=5)
    assert fish.path.read_text() == "- cmd: echo a\\\\b\n  when: 5\n"
    assert sh.read_entries(fish, 5) == ["echo a\\b"]
    csh = HistoryFile(tmp_path / ".history", "tcsh", Format.CSH)
    sh.append(csh, "ls", now=7)
    assert csh.path.read_text() == "#+7\nls\n"


def test_append_redacts_secrets_and_webhook_urls(tmp_path):
    hf = HistoryFile(tmp_path / ".bash_history", "bash", Format.BASH)
    sh.append(hf, f"export OPENROUTER_API_KEY={SECRET}")
    sh.append(hf, f"gh secret set X --body {HOOK}")
    text = hf.path.read_text()
    assert SECRET not in text and "ae2e4265" not in text
    assert "export OPENROUTER_API_KEY=[REDACTED]" in text


def test_append_skips_leading_space_blank_and_ksh(tmp_path):
    hf = HistoryFile(tmp_path / ".bash_history", "bash", Format.BASH)
    assert not sh.append(hf, " export TOKEN=x")
    assert not sh.append(hf, "   ")
    assert not hf.path.exists()
    ksh = HistoryFile(tmp_path / ".sh_history", "ksh", Format.KSH)
    assert not sh.append(ksh, "ls") and not ksh.path.exists()


def test_append_joins_lines(tmp_path):
    hf = HistoryFile(tmp_path / ".bash_history", "bash", Format.BASH)
    sh.append(hf, "echo a\necho b")
    assert hf.path.read_text() == "echo a echo b\n"


def test_append_unwritable_returns_false(tmp_path):
    folder = tmp_path / "ro"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        hf = HistoryFile(folder / "h", "bash", Format.BASH)
        assert not sh.append(hf, "ls")
    finally:
        folder.chmod(0o700)


def test_appender_keeps_run_order_with_concurrent_flushes(tmp_path):
    hf = HistoryFile(tmp_path / ".bash_history", "bash", Format.BASH)
    writer = sh.Appender()
    n = 50
    gate = threading.Barrier(n)  # every flush starts together, the worst case for ordering

    def flush():
        gate.wait()
        writer.flush()

    threads = [threading.Thread(target=flush) for _ in range(n)]
    for i, t in enumerate(threads):
        writer.queue(hf, f"cmd {i}")
        t.start()
    for t in threads:
        t.join()
    assert sh.read_entries(hf, 100) == [f"cmd {i}" for i in range(n)]
