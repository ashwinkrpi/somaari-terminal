"""Rotating JSONL file log for the `somaari_ai` logger tree. Every record goes through redact.py."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from somaari_ai.config import AppConfig, app_paths, get_config
from somaari_ai.redact import redact_text

LOGGER_NAME = "somaari_ai"
LOG_FILENAME = "somaari-ai.jsonl"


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
        if getattr(h, "_somaari_ai", False):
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
        null._somaari_ai = True  # type: ignore[attr-defined]
        logger.addHandler(null)
        logger.setLevel(logging.CRITICAL + 1)
        return None

    log_dir = log_dir or app_paths().log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILENAME
    handler = RotatingFileHandler(
        log_file, maxBytes=cfg.max_bytes, backupCount=cfg.backup_count, encoding="utf-8"
    )
    handler.setFormatter(JsonlRedactingFormatter())
    handler._somaari_ai = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    logger.setLevel(cfg.level)
    return log_file
