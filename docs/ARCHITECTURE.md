# somaari-ai — Architecture notes

Read this when working on routing, security, AI or the executor. Update it as the design evolves.

- **Routing order:** builtins (cd, export, clear, history, exit, help) → deterministic detector
  (URL, existing path, search prefix, app alias, clear shell command) → Jev.
  `detector.detect()` returns a `models.RouteDecision` or None (→ Jev from Stage 6). Opening URLs,
  files, searches and apps is `openers.py` (detached, no shell, http(s) only, never executables).
- **Jev** answers a Choice (intent) + Noul (destructive risk) in one call, and a Choice over real
  candidates Python gathers (files, folders, apps). It can never invent a path.
- **Generator:** OpenRouter `openrouter/free` (primary; random free model per request) → Claude API
  (fallback on timeout/429/5xx or invalid JSON after one retry), behind `privacy.allow_cloud`. Ollama is optional and off by default (RAM); detected, never started.
  Turns natural-language shell requests into one proposed command; `ask_ai` answers text only — no execution.
- **Capability-aware routing:** if no generator is available, `shell_request`/`ask_ai` are not routed;
  the user gets "No AI generator available" and the chooser.
- **security.validate(command, origin)** is origin-aware:
  - user-typed: trusted, except sudo/destructive → confirm
  - AI-generated: runs only if every part is on the read-only allowlist; otherwise confirm
  - hard-block list: never runs, even with confirmation
- **Executor:** PTY + new process group. Stop = SIGINT → SIGTERM → SIGKILL to the group.
  Full-screen/interactive programs and sudo password prompts hand off to xfce4-terminal.
  Input order in the GUI: builtins.py (simple lines only; per-window `Session` cwd/env) → handoff
  check → `CommandRunner` (executor.py) on the worker pool. stdout and stderr use separate PTYs;
  exit via pidfd, stop via a self-pipe, so nothing polls. Core modules (session, builtins, ansi,
  executor) import no Qt.
- **Layout:** src/somaari_ai/ (core), src/somaari_ai/ai/ (Jev, generator, OpenRouter, Anthropic, Ollama),
  src/somaari_ai/gui/. GUI imports core, never the reverse.
- **Paths:** user config `~/.config/somaari-ai/config.yaml`; data/logs/history `~/.local/share/somaari-ai/`.
  Repo on the dev Pi: `~/code/ai-projects/somaari-ai` — app code and scripts must never depend on this location.
- **Stack:** Python 3.11+, PySide6 6.8.x (pinned — glibc 2.36 on this Pi), pydantic v2, PyYAML,
  python-dotenv, platformdirs, TypeSafe SDK, httpx (OpenRouter/Ollama), anthropic SDK (fallback, lazy), bashlex (if chosen),
  ruff, pytest, pytest-qt. No database. X11 session.
