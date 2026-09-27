# somaari-ai — Architecture notes

Read this when working on routing, security, AI or the executor. Update it as the design evolves.

- **Routing order:** builtins (cd, export, clear, history, exit, help) → deterministic detector
  (URL, existing path, search prefix, app alias, clear shell command) → Jev.
- **Jev** answers a Choice (intent) + Noul (destructive risk) in one call, and a Choice over real
  candidates Python gathers (files, folders, apps). It can never invent a path.
- **Generator** (Ollama by default; optional cloud chain behind `privacy.allow_cloud`) turns
  natural-language shell requests into one proposed command. `local_ai` answers text only — no execution.
- **security.validate(command, origin)** is origin-aware:
  - user-typed: trusted, except sudo/destructive → confirm
  - AI-generated: runs only if every part is on the read-only allowlist; otherwise confirm
  - hard-block list: never runs, even with confirmation
- **Executor:** PTY + new process group. Stop = SIGINT → SIGTERM → SIGKILL to the group.
  Full-screen/interactive programs and sudo password prompts hand off to xfce4-terminal.
- **Layout:** src/somaari_ai/ (core), src/somaari_ai/ai/ (Jev, generator, Ollama, cloud),
  src/somaari_ai/gui/. GUI imports core, never the reverse.
- **Paths:** user config `~/.config/somaari-ai/config.yaml`; data/logs/history `~/.local/share/somaari-ai/`.
  Repo on the dev Pi: `~/code/ai-projects/somaari-ai` — app code and scripts must never depend on this location.
- **Stack:** Python 3.11+, PySide6 (GTK4 fallback if Stage 0 says so), pydantic v2, PyYAML,
  python-dotenv, platformdirs, TypeSafe SDK, bashlex (if chosen), ruff, pytest, pytest-qt. No database.
