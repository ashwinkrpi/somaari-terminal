from somaari_ai.__main__ import main


def test_check_prints_paths_and_exits_zero(isolated_home, capsys):
    assert main(["--check"]) == 0
    out = capsys.readouterr().out
    assert str(isolated_home / ".config" / "somaari-ai" / "config.yaml") in out
    assert str(isolated_home / ".local" / "share" / "somaari-ai" / "logs") in out
    assert "config         : OK" in out
    # --check is read-only
    assert not (isolated_home / ".local").exists()


def test_check_reports_invalid_config(user_config_file, capsys):
    user_config_file.write_text("ui:\n  font_size: 1\n")
    assert main(["--check"]) == 2
    assert "ui.font_size" in capsys.readouterr().err


def test_no_args_exits_zero(capsys):
    assert main([]) == 0
