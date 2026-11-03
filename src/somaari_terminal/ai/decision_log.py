"""Jev decisions as JSONL (data/logs/jev-decisions.jsonl) for threshold calibration.

Kept apart from the app log so it can be analysed on its own. The user's text is redacted
(redact.py) and truncated; everything else is labels and numbers.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from somaari_terminal.config import AppConfig, app_paths
from somaari_terminal.logging_setup import PrivateRotatingFileHandler, private_log_dir
from somaari_terminal.redact import redact_text

LOGGER_NAME = (
    "somaari_terminal_decisions"  # outside the somaari_terminal tree: never mixed into the app log
)
FILENAME = "jev-decisions.jsonl"
MAX_INPUT_CHARS = 500

_log = logging.getLogger(LOGGER_NAME)
_log.propagate = False


class _PassThrough(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return record.getMessage()


def _remove_handlers() -> None:
    for h in list(_log.handlers):
        _log.removeHandler(h)
        h.close()


def setup_decision_log(cfg: AppConfig, log_dir: Path | None = None) -> Path | None:
    """Attach the rotating JSONL file. Returns its path, or None when disabled."""
    _remove_handlers()
    if not (cfg.jev.log_decisions and cfg.logging.enabled):
        _log.setLevel(logging.CRITICAL + 1)
        return None
    path = private_log_dir(log_dir or app_paths().log_dir, FILENAME)
    handler = PrivateRotatingFileHandler(
        path,
        maxBytes=cfg.logging.max_bytes,
        backupCount=cfg.logging.backup_count,
        encoding="utf-8",
    )
    handler.setFormatter(_PassThrough())
    _log.addHandler(handler)
    _log.setLevel(logging.INFO)
    return path


def close_decision_log() -> None:
    _remove_handlers()


def record(text: str, **fields: Any) -> None:
    """Append one decision. `text` is redacted here; other fields must not hold free text."""
    if not _log.handlers:
        return
    entry = {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "input": redact_text(text)[:MAX_INPUT_CHARS],
        **fields,
    }
    _log.info("%s", json.dumps(entry, ensure_ascii=False, sort_keys=False))
