# somaari-terminal — Architecture notes

Read this when working on routing, security, AI or the executor. Update it as the design evolves.

- **Routing order:** builtins (cd, pwd, export, unset, clear, history, exit, help, about) → deterministic detector
  (URL, existing path, search prefix, app alias, clear shell command) → Jev. `router.route_local()`
  (builtins + `detector.detect()`, GUI thread, fast) returns a `RouteOutcome` or None; None →
  `router.route_ai()` on the worker pool. `router.route()` chains both for scripts/tests. Opening
  URLs, files, searches and apps is `openers.py` (detached, no shell, http(s) only, never executables).
- **Jev** (`ai/jev_client.py`, official SDK, sync client on the worker pool) answers an intent
  Choice (shell_request, open_file, open_directory, open_application, web_search, ask_ai, help,
  unknown) + a destructive-risk Noul in ONE request. Questions and threshold defaults live only in
  `ai/jev_questions.py` (config `router.act/ask_threshold` may override). State (`context.py`):
  `request`, `system.{os,desktop}`, `current_folder` (name only unless `privacy.share_paths`),
  `installed_apps`, and `recent_turns` when there are any (Stage 9). Gate: confidence ≥ act → act; ≥ ask → chooser; below → "not sure" + chooser.
  Every answer is shown as `[AI] intent: … · confidence …`; at "act", web_search (query:
  detector's prefix extractor, else raw text) and help run directly, open_* go to target
  resolution and shell_request/ask_ai to the generator. A Jev answer never becomes a shell
  command by itself. Each decision (redacted input, answer, probabilities, confidence, risk, gate,
  latency) goes to `logs/jev-decisions.jsonl`. No key / disabled / `privacy.allow_cloud` off (Jev is
  a cloud service) / offline / auth / 429 →
  "AI routing unavailable — type a command, path or URL." and status "Jev offline"/"Jev off";
  everything deterministic keeps working.
- **Target resolution (Stage 7):** a confident open_file/open_directory/open_application intent
  triggers a second Jev request. `candidates.gather()` collects real candidates (cwd depth 1–2;
  newest items of `candidates.recent_dirs`; the recent dirs, bookmarks and home's top folders for
  directories; `AppRegistry.list_apps()` for apps) with per-source/total caps (≤120), a time
  budget, no symlinks out of home, dotfiles only on request, and a type filter from words like
  "pdf"/"photo". Labels (type, size, relative age, location) are built in code; names only if
  `privacy.share_filenames`, full paths only if `privacy.share_paths`. The state lists them under
  opaque ids (`c01…`); a Choice over the ids + `none` and an "exists" Noul come back
  (line-by-line-search cookbook pattern). Open only if choice ≠ none, confidence ≥ act and
  exists ≥ `TARGET_EXISTS_THRESHOLD`; the path opened is the candidate's own (`openers.open_path`
  still refuses executables). Otherwise the top ≤5 go to a clickable chooser in the output
  (`TerminalView.append_link`, href `choose:<serial>:<id>`); a click resolves only ids in the
  current chooser's map, and each new request expires it. Jev can never invent a path.
- **History and context (Stage 9):** each submitted line is a `history.Turn` (redacted input,
  route, command run, `ResultSummary`: exit code, first/last 3 output lines, files the output
  listed, things opened). `TurnHistory` is an in-memory ring (`history.max_turns`); finished turns
  go to `history/turns.jsonl` if `history.persist`. Up/Down recall and the History panel come
  from the login shell's own history file (`shell_history.py`: `history.shell_history_file`, else
  `$HISTFILE`, else `HISTFILE=` in the rc files, else the shell's default; zsh/bash/fish/tcsh,
  ksh/mksh read-only), re-read on change (QFileSystemWatcher); commands that run are appended
  to it, redacted, if `history.save_commands`. `context.recent_turns()` turns the last
  `history.context_turns` into `RecentTurn` summaries trimmed to `history.context_chars` (privacy
  switches apply); Jev state and generator JSON carry them as `recent_turns`, ask_ai after the
  output block. `context.recent_paths()` feeds listed/opened paths into `candidates.gather()`
  first (source `history`, labelled), so "open the main one" after "show the python files" picks
  a real listed file. Raw output never goes into AI context.
- **UX (Stage 10):** `router.decision_lines()` = the grey `[AI] intent: … · 93%` block with
  indented `query:` / `target:` / `may change system state` lines (`ui.show_decisions`; false = one
  line, `[AI] web search 93% → query`); the command itself is always shown by the proposal line.
  Choosers are clickable lines + number keys (1–9 on an empty input, `CommandInput.choice_count`):
  target chooser (`choose:<serial>:<id>`), low-confidence chooser (`router.chooser_options()`:
  Have AI write the command / Web search / Open file… / Launch <app> / Ask AI / Open URL / Run as
  shell command, ranked by Jev's probabilities, Cancel last; URL/app only if the text names one,
  AI options only with a generator) and the no-generator chooser, both `act:<serial>:<action>`.
  A chooser acts only on its own options and expires when used or at the next request. "Run as
  shell" is exactly the typed text, user origin, through security.validate; "Open file…" is a
  QFileDialog in the cwd → `open_path`. Messages: errors red (STDERR: router errors, blocked,
  opener errors), degraded-but-usable amber (WARNING: AI routing unavailable, No AI generator
  available, AI generator unavailable/Ollama not running, busy), notes grey (SYSTEM).
- **Status bar (Stage 10):** run state · `AI: Jev …` · `Generator: ready | none available |
  failed | <provider> · <model>` (who answered last) · `Ollama: off | ok | not running` · cwd.
  Updated from what AI calls already return — cloud services are never pinged. Only Ollama, when
  enabled, is probed (`Generator.ollama_status()`, cached 60 s) on the worker pool: when the window
  is shown, then by a 60 s QTimer that runs only while it is visible; `ollama.enabled: false` →
  "Ollama: off", never contacted.
- **Settings (Stage 10):** `gui/settings_dialog.py` edits ui, jev.enabled, thresholds, generator
  providers/models, ollama, privacy, search engine, browser, handoff terminal →
  `config.save_user_settings()` (validates the merged config first, writes only non-default values
  to `~/.config/somaari-terminal/config.yaml`, keeps other user keys) → `MainWindow.apply_config()`
  rebuilds the Jev/generator clients (old ones closed at exit). Keys are never shown or edited.
- **Tab completion (Stage 10, `completion.py`):** word before the cursor; command position →
  PATH executables (cached per PATH, refreshed on dir mtime) + builtins, else files/folders
  (cwd-relative, `~`, hidden only after `.`); one match completes (`/` or space; escaped or inside
  the open quote), several extend to the common prefix or are listed. Runs on the worker pool; the
  result is dropped if the input changed meanwhile.
- **Keys:** `envfile.load_api_keys()` (app start only) copies just TYPESAFE/ANTHROPIC/OPENROUTER
  keys from the repo `.env` or `~/.config/somaari-terminal/.env`; session env strips them from children.
- **Generator (Stage 8, `ai/generator.py`):** a confident shell_request / ask_ai goes to the
  generator on the worker pool. Chain = `generator.providers` (OpenRouter `openrouter/free` →
  Claude `claude-haiku-4-5`); Ollama is appended only when `ollama.enabled` (probed with
  `GET /api/version`, cached 60 s, never started or pulled). **Any** provider error (connection,
  timeout, 429, 5xx, bad key/no credits, other 4xx) moves on to the next provider; an answer that
  isn't a valid `CommandProposal` (strict Pydantic, one ```json fence tolerated) is retried once on
  the same provider first. A valid answer — "cannot" included — is final. All invalid →
  "Router error: invalid proposal received."; all down → "AI generator unavailable — <why each>".
  Providers: `openrouter_client.py` (httpx2; strict json_schema + `provider.require_parameters`;
  records the free model the router picked; extra `openrouter_reasoning_tokens`),
  `anthropic_client.py` (httpx2, raw Messages API, `anthropic-version: 2023-06-01`;
  `output_config` json_schema; no retries — the chain is the retry), `ollama_client.py` (httpx2). Cloud providers check
  `privacy.allow_cloud` + key before building a client and again before every request.
- **What the generator is told:** `GenContext` = request (capped, redacted), OS name, shell, cwd
  (folder name unless `privacy.share_paths`). ask_ai: the request, plus — only for "summarise
  that"-style requests (`refers_to_last_output`) — the ANSI-stripped, redacted tail of the last
  command's output (≤ `privacy.output_chars`). Never env vars, `.env` or full output.
- **Proposal flow (GUI):** `[AI via <provider> · <model>] proposed: <cmd> — <explanation>` + an
  "edit instead (Alt+E)" link → `run_shell(cmd, origin="ai", ai_risk_hint=destructive ≥
  DESTRUCTIVE_RISK_THRESHOLD)` → allow runs, confirm dialog, block. Alt+E / the link / Cancel put
  the command into the input; sent from there it is user-typed (user-origin policy). "cannot" and
  errors run nothing. ask_ai streams `[AI via …]` + text (falls back only before the first chunk)
  and has no execution path. Stop abandons a proposal (like Jev) and cancels a stream.
- **Capability-aware routing:** the Jev job also asks `generator.available()`; without a generator
  a confident shell_request/ask_ai is not routed: "No AI generator available." + a clickable
  chooser (`act:<serial>:search|type|cancel`), and the low-confidence chooser drops "run a
  command"/"ask AI". When Ollama is enabled and down, its cached probe result (`Ollama not
  running (<url>).`) is shown above that chooser and in the status bar.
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
- **Flow for shell commands:** `Controller.run_shell(command, origin)` → validate → allow:
  dispatch; confirm: the front end's `confirm()` — in the GUI `ConfirmDialog` (window-modal, Cancel default, Enter never approves; Alt+R = Run once, Alt+C/Esc = Cancel) → dispatch
  on "Run once" (in the CLI: the same reasons, then `Run this? [y/N]`); block: `blocked: …` line +
dialog with Close only (the CLI never prompts). Dispatch = external terminal if
  `executor.handoff_reason` names a full-screen program (also under sudo) or a root shell
  (`sudo -i`, `su`), or `result.privileged` with `terminal.privileged_in_handoff`; else the PTY
  executor. sudo itself runs in the PTY view. The CLI's hand-off runs the program on the user's own
  tty in the foreground instead of a terminal window.
- **Executor:** PTY + new process group. Stop = SIGINT → SIGTERM → SIGKILL to the group.
  The stdout PTY is the controlling terminal, in cooked mode: while a command runs the input line
  writes to it (`CommandRunner.write_input`; Ctrl+D = EOF), and a password prompt (echo off, line
  editing on) masks the input, which is never saved. Full-screen programs hand off to xfce4-terminal.
  Input order in the GUI: builtins.py (simple lines only; per-window `Session` cwd/env) → handoff
  check → `CommandRunner` (executor.py) on the worker pool. stdout and stderr use separate PTYs;
  exit via pidfd, stop via a self-pipe, so nothing polls. Core modules (session, builtins, ansi,
  executor) import no Qt.
- **Performance (Stage 12):** heavy modules load on first use (TypeSafe SDK, httpx2, tree-sitter via `security.warm()` on the worker pool); the Ollama
  probe runs after the window shows. `--profile` (`profiling.py`) logs startup phases and
  per-input step timings, never the typed text; `scripts/perf_bench.py` measures them
  (docs/PERFORMANCE.md).
- **Acceptance and calibration (Stage 13):** `tests/acceptance/` drives the real `MainWindow`
  through every Part E row with Jev and the generator faked, recording `security.validate()`
  verdicts, PTY starts, terminal handoffs and detached launches instead of running them
  (`accept_helpers.Term`). docs/ACCEPTANCE.md is the manual live checklist.
  `scripts/calibrate.py` joins `jev-decisions.jsonl` (current `questions_version` only by
  default) with a hand-labelled CSV and prints accuracy and suggested `router.act/ask_threshold`;
  it never edits config.
- **Layout:** src/somaari_terminal/ (core, router, context, profiling, controller, cli,
  cli_commands, favourites, shell_history, output), src/somaari_terminal/ai/ (jev_questions,
  jev_client, decision_log, generator, openrouter_client, anthropic_client, ollama_client),
  src/somaari_terminal/gui/, prompts/ (LLM prompts: command_generator.txt, answer.txt), scripts/
  (jev_smoke, generator_smoke, perf_bench, calibrate — dev tools, not imported by the app),
  tests/ (+ tests/acceptance/). GUI imports core, never the reverse; `app.py` is the only
  non-GUI module that imports Qt (lazily, to start the window).
- **Controller (Stage 15):** `controller.py` (no Qt) sits between the core and the front ends. It
  owns the Session, turn history, shell-history list, favourites and AI clients, and decides what
  happens to each submitted line: route → Jev → chooser/generator → `security.validate` →
  confirm → dispatch. A front end implements `controller.FrontEnd` (show a line, ask for
  confirmation, run a `Job`, hand off, open a target, …). Blocking work is handed over as a
  `Job`; the controller never starts threads or timers. `gui/main_window.py` is the Qt front end
  (jobs on its worker pool); `output.py` holds the output kinds and prompt text both front ends
  share.
- **CLI (Stage 16):** `cli.py` is the second front end: a line-mode prompt on stdlib readline for
  SSH sessions with no display (`--cli`, or automatically when `app.has_display()` is false). It
  never imports Qt. Jobs run inline; while a command runs one helper thread passes typed keys to
  its PTY and turns Ctrl+C into a stop. Hand-off programs run on the user's own terminal. With no
  display, openers print the URL/path instead of launching, and copy uses OSC 52.
  `cli_commands.py` (Stage 17) holds its CLI-only commands — `fav`, `!N`, `config`, `status` —
  which replace the side panel, Settings dialog and status bar and share their data files.
- **Paths:** user config `~/.config/somaari-terminal/config.yaml`; data/logs/history `~/.local/share/somaari-terminal/`.
  `install.sh` links `~/.local/bin/somaari-terminal` → the checkout's `run.sh` (only a free path or
  an existing link to a `run.sh` is written; `uninstall.sh` removes it only if it points here).
  Repo on the dev Pi: `~/code/ai-projects/somaari-terminal` — app code and scripts must never depend on this location.
- **Stack:** Python 3.11+, PySide6 6.8.x (pinned — glibc 2.36 on this Pi), pydantic v2, PyYAML,
  python-dotenv, platformdirs, tree-sitter + tree-sitter-bash (security parser, lazy), TypeSafe SDK,
  httpx2 (OpenRouter, Claude and Ollama over raw HTTP; already used by the TypeSafe SDK),
  ruff, pytest, pytest-qt. No database. X11 session.
