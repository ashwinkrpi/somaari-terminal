# Changelog

- [2026-09-27] Stage 0 environment inspection → docs/ENVIRONMENT.md — confirm PySide6 works on the Pi before building
- [2026-09-27] Stage 1 scaffold: pyproject (PySide6-Essentials 6.8.x), venv layout, ruff + pytest config — skeleton the rest hangs on
- [2026-09-27] config.py: default.yaml + user overlay, frozen Pydantic models, get_config() — one validated source of settings
- [2026-09-27] redact.py: mask keys, tokens, URL creds, -p passwords, high-entropy strings — never log secrets
- [2026-09-27] logging_setup.py: rotating JSONL log, redacted, level/enable from config — debuggable without leaking secrets
- [2026-09-27] `python -m somaari_ai --check` prints resolved paths — verify install/config quickly
- [2026-09-27] Stage 2 GUI shell: main window, dark terminal output with coloured spans, prompt, Run/Stop, status bar, settings placeholder — first visible app; commands echoed only
- [2026-09-27] Terminal keys: Enter, Up/Down history, Ctrl+C stop signal, Ctrl+L, Ctrl+Shift+C/V, Ctrl+D, Tab reserved — terminal muscle memory works from day one
- [2026-09-27] gui/worker.py: QThreadPool worker with streamed output, cooperative cancel, redacted errors; `:demo` fake 3 s job — later stages run work off the GUI thread
- [2026-09-27] `somaari-ai` / `python -m somaari_ai` launch the window; clear error and exit 1 when no display — usable from SSH with DISPLAY=:0
- [2026-09-27] Font fallback checks installed families, not QFontInfo.fixedPitch() — fontconfig reports Noto Sans Mono as proportional
