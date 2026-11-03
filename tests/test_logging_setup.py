import json
import logging

from somaari_terminal.ai import decision_log
from somaari_terminal.config import AppConfig
from somaari_terminal.logging_setup import LOG_FILENAME, setup_logging


def _cfg(**logging_overrides) -> AppConfig:
    return AppConfig.model_validate({"logging": logging_overrides})


def _flush():
    for h in logging.getLogger("somaari_terminal").handlers:
        h.flush()


def test_log_file_created_in_data_dir(isolated_home):
    path = setup_logging(_cfg())
    assert path == isolated_home / ".local" / "share" / "somaari-terminal" / "logs" / LOG_FILENAME
    logging.getLogger("somaari_terminal.test").info("hello %s", "world")
    _flush()
    entry = json.loads(path.read_text().splitlines()[-1])
    assert entry["msg"] == "hello world"
    assert entry["level"] == "INFO"
    assert entry["logger"] == "somaari_terminal.test"
    assert entry["ts"].endswith("+00:00")


def test_secrets_are_redacted_in_file(tmp_path):
    path = setup_logging(_cfg(), log_dir=tmp_path)
    log = logging.getLogger("somaari_terminal.x")
    log.warning("running ANTHROPIC_API_KEY=%s", "sk-ant-api03-abcdefghijklmnopqrstuvwxyz")
    try:
        raise RuntimeError("token ghp_abcdefghijklmnopqrstuvwxyz0123456789")
    except RuntimeError:
        log.exception("failed with Bearer abcdef1234567890")
    _flush()
    text = path.read_text()
    assert "sk-ant" not in text
    assert "ghp_" not in text
    assert "abcdef1234567890" not in text
    lines = [json.loads(line) for line in text.splitlines()]
    assert lines[0]["msg"] == "running ANTHROPIC_API_KEY=[REDACTED]"
    assert "[REDACTED]" in lines[1]["exc"]


def test_level_from_config(tmp_path):
    path = setup_logging(_cfg(level="WARNING"), log_dir=tmp_path)
    log = logging.getLogger("somaari_terminal")
    log.info("quiet")
    log.warning("loud")
    _flush()
    msgs = [json.loads(line)["msg"] for line in path.read_text().splitlines()]
    assert msgs == ["loud"]


def test_disabled_creates_no_file(isolated_home):
    assert setup_logging(_cfg(enabled=False)) is None
    logging.getLogger("somaari_terminal").error("nothing")
    assert not (isolated_home / ".local").exists()


def test_setup_is_idempotent(tmp_path):
    setup_logging(_cfg(), log_dir=tmp_path)
    setup_logging(_cfg(), log_dir=tmp_path)
    # Count only our handlers; pytest attaches its own capture handlers to loggers.
    ours = [
        h
        for h in logging.getLogger("somaari_terminal").handlers
        if getattr(h, "_somaari_terminal", False)
    ]
    assert len(ours) == 1


def test_rotation(tmp_path):
    path = setup_logging(_cfg(max_bytes=10_000, backup_count=2), log_dir=tmp_path)
    log = logging.getLogger("somaari_terminal")
    for i in range(400):
        log.info("line %d %s", i, "x" * 80)
    _flush()
    assert path.exists()
    assert (tmp_path / f"{LOG_FILENAME}.1").exists()
    assert not (tmp_path / f"{LOG_FILENAME}.3").exists()


def _mode(path) -> int:
    return path.stat().st_mode & 0o777


def test_log_dir_and_files_are_private(tmp_path):
    log_dir = tmp_path / "logs"
    path = setup_logging(_cfg(max_bytes=10_000, backup_count=2), log_dir=log_dir)
    log = logging.getLogger("somaari_terminal")
    for i in range(400):
        log.info("line %d %s", i, "x" * 80)
    _flush()
    assert _mode(log_dir) == 0o700
    assert _mode(path) == 0o600
    assert _mode(log_dir / f"{LOG_FILENAME}.1") == 0o600  # files made by rotation too


def test_files_from_older_versions_are_tightened(tmp_path):
    tmp_path.chmod(0o755)
    old = [tmp_path / LOG_FILENAME, tmp_path / f"{LOG_FILENAME}.1"]
    for f in old:
        f.write_text("{}\n")
        f.chmod(0o644)
    setup_logging(_cfg(), log_dir=tmp_path)
    assert _mode(tmp_path) == 0o700
    assert [_mode(f) for f in old] == [0o600, 0o600]


def test_decision_log_is_private(tmp_path):
    (tmp_path / decision_log.FILENAME).write_text("")
    (tmp_path / decision_log.FILENAME).chmod(0o644)
    path = decision_log.setup_decision_log(AppConfig(), tmp_path)
    decision_log.record("open the report", kind="intent")
    decision_log.close_decision_log()
    assert _mode(tmp_path) == 0o700
    assert _mode(path) == 0o600
    assert "open the report" in path.read_text()
