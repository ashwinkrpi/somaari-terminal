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
- **security.validate(command, origin, ctx, ai_risk_hint=False)** is origin-aware and final
  (pure; the only I/O is `which` for pip-in-venv). Verdict = max over findings, allow < confirm < block:
  - hard-block list (both origins, never runs, not even with confirmation): recursive rm/chmod/chown
    on a protected path or its ancestor/glob (`/`, `~`, `/etc`, `*` in ~…), mkfs, writes to disk
    devices or `/boot`, fork bombs, curl|wget into a shell. Config lists can only add.
  - user-typed: trusted, except privilege (sudo/doas/pkexec/su) and `security.user_confirm`
    patterns (rm -r/-f, systemctl start…, apt install…, git reset --hard…) plus pip-outside-venv
    and `kill -9 1` → confirm.
  - AI-generated: allow only if every simple command matches `security.ai_readonly` (leading words)
    and not `ai_readonly_deny`, with no wrappers, env prefixes, write redirects, substitution, `&`
    or functions; otherwise confirm. Computed command names, unparseable text → block.
  - `ai_risk_hint` (Jev's destructive-risk judgement, thresholded by the caller) only raises
    allow → confirm. Nothing lowers a verdict.
  - Parsing: tree-sitter-bash (lazy; `security.warm()` on the worker pool). Quote removal, `$VAR`
    and `~` expansion from the session env, `cd` tracking, and unwrapping of sudo/env/xargs/
    `bash -c`/eval/`find -exec` (patterns.py has the list syntax). Unparseable text still gets a
    fallback hard-block scan.
- **GUI flow for shell commands:** `MainWindow.run_shell(command, origin)` → validate → allow:
  dispatch; confirm: `ConfirmDialog` (window-modal, Cancel default, Enter never approves) → dispatch
  on "Run once"; block: `blocked: …` line + dialog with Close only. Dispatch = external terminal if
  `result.privileged` or `executor.handoff_reason`, else the PTY executor.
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
  python-dotenv, platformdirs, tree-sitter + tree-sitter-bash (security parser, lazy), TypeSafe SDK,
  httpx (OpenRouter/Ollama), anthropic SDK (fallback, lazy),
  ruff, pytest, pytest-qt. No database. X11 session.
