"""Rotating JSONL log for the `somaari_terminal` logger tree. All records go through redact.py."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from somaari_terminal.config import AppConfig, app_paths, get_config
from somaari_terminal.redact import redact_text

LOGGER_NAME = "somaari_terminal"
LOG_FILENAME = "somaari-terminal.jsonl"


class PrivateRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler whose files are 0600, like history: logs hold the user's (redacted) text.

    Rotation renames the file (mode kept) and reopens through _open, so every file stays private.
    """

    def _open(self):  # type: ignore[override]
        fd = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.fchmod(fd, 0o600)  # a file created by an older version may still be 0644
        return os.fdopen(fd, "a", encoding=self.encoding, errors=self.errors)


def private_log_dir(log_dir: Path, filename: str) -> Path:
    """Make log_dir 0700 and tighten log files older versions left 0644. Returns the log path."""
    log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_dir.chmod(0o700)
    for old in log_dir.glob(f"{filename}*"):
        if old.is_file() and not old.is_symlink():
            old.chmod(0o600)
    return log_dir / filename


class JsonlRedactingFormatter(logging.Formatter):
    """One JSON object per line; message and traceback are redacted after formatting."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_text(record.getMessage()),
        }
        if record.exc_info:
            entry["exc"] = redact_text(self.formatException(record.exc_info))
        if record.stack_info:
            entry["stack"] = redact_text(self.formatStack(record.stack_info))
        return json.dumps(entry, ensure_ascii=False)


def _remove_our_handlers(logger: logging.Logger) -> None:
    for h in list(logger.handlers):
        if getattr(h, "_somaari_terminal", False):
            logger.removeHandler(h)
            h.close()


def setup_logging(config: AppConfig | None = None, log_dir: Path | None = None) -> Path | None:
    """Configure the app logger. Returns the log file path, or None when logging is disabled.

    Safe to call again (e.g. after a settings change): previous handlers are replaced.
    """
    cfg = (config or get_config()).logging
    logger = logging.getLogger(LOGGER_NAME)
    logger.propagate = False
    _remove_our_handlers(logger)

    if not cfg.enabled:
        null = logging.NullHandler()
        null._somaari_terminal = True  # type: ignore[attr-defined]
        logger.addHandler(null)
        logger.setLevel(logging.CRITICAL + 1)
        return None

    log_file = private_log_dir(log_dir or app_paths().log_dir, LOG_FILENAME)
    handler = PrivateRotatingFileHandler(
        log_file, maxBytes=cfg.max_bytes, backupCount=cfg.backup_count, encoding="utf-8"
    )
    handler.setFormatter(JsonlRedactingFormatter())
    handler._somaari_terminal = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    logger.setLevel(cfg.level)
    return log_file
