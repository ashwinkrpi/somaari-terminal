import json
import logging

from somaari_ai.config import AppConfig
from somaari_ai.logging_setup import LOG_FILENAME, setup_logging


def _cfg(**logging_overrides) -> AppConfig:
    return AppConfig.model_validate({"logging": logging_overrides})


def _flush():
    for h in logging.getLogger("somaari_ai").handlers:
        h.flush()


def test_log_file_created_in_data_dir(isolated_home):
    path = setup_logging(_cfg())
    assert path == isolated_home / ".local" / "share" / "somaari-ai" / "logs" / LOG_FILENAME
    logging.getLogger("somaari_ai.test").info("hello %s", "world")
    _flush()
    entry = json.loads(path.read_text().splitlines()[-1])
    assert entry["msg"] == "hello world"
    assert entry["level"] == "INFO"
    assert entry["logger"] == "somaari_ai.test"
    assert entry["ts"].endswith("+00:00")


def test_secrets_are_redacted_in_file(tmp_path):
    path = setup_logging(_cfg(), log_dir=tmp_path)
    log = logging.getLogger("somaari_ai.x")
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
    log = logging.getLogger("somaari_ai")
    log.info("quiet")
    log.warning("loud")
    _flush()
    msgs = [json.loads(line)["msg"] for line in path.read_text().splitlines()]
    assert msgs == ["loud"]


def test_disabled_creates_no_file(isolated_home):
    assert setup_logging(_cfg(enabled=False)) is None
    logging.getLogger("somaari_ai").error("nothing")
    assert not (isolated_home / ".local").exists()


def test_setup_is_idempotent(tmp_path):
    setup_logging(_cfg(), log_dir=tmp_path)
    setup_logging(_cfg(), log_dir=tmp_path)
    # Count only our handlers; pytest attaches its own capture handlers to loggers.
    ours = [h for h in logging.getLogger("somaari_ai").handlers if getattr(h, "_somaari_ai", False)]
    assert len(ours) == 1


def test_rotation(tmp_path):
    path = setup_logging(_cfg(max_bytes=10_000, backup_count=2), log_dir=tmp_path)
    log = logging.getLogger("somaari_ai")
    for i in range(400):
        log.info("line %d %s", i, "x" * 80)
    _flush()
    assert path.exists()
    assert (tmp_path / f"{LOG_FILENAME}.1").exists()
    assert not (tmp_path / f"{LOG_FILENAME}.3").exists()
