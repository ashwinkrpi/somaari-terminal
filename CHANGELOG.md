# Changelog

- [2026-09-27] Stage 0 environment inspection → docs/ENVIRONMENT.md — confirm PySide6 works on the Pi before building
- [2026-09-27] Stage 1 scaffold: pyproject (PySide6-Essentials 6.8.x), venv layout, ruff + pytest config — skeleton the rest hangs on
- [2026-09-27] config.py: default.yaml + user overlay, frozen Pydantic models, get_config() — one validated source of settings
- [2026-09-27] redact.py: mask keys, tokens, URL creds, -p passwords, high-entropy strings — never log secrets
- [2026-09-27] logging_setup.py: rotating JSONL log, redacted, level/enable from config — debuggable without leaking secrets
- [2026-09-27] `python -m somaari_ai --check` prints resolved paths — verify install/config quickly
