# somaari-ai — Claude Code Build Plan (Raspberry Pi 5)

An AI-assisted terminal for Raspberry Pi 5 / Twister OS / XFCE. You type a Linux command, a URL, a path, an app name, a web search or a plain-English request. somaari-ai works out what you meant, checks it against a local safety policy, and then runs it.

This file is written to be driven by **Claude Code running on the Pi itself**. Each stage below has a ready-to-paste prompt, a "done when" checklist and a commit message.

---

## Part A — Review of the original spec

The original milestone list was a good start. The separation of "AI decides, Python validates, Linux executes" is the right instinct and is kept. But a few things would have caused trouble during the build, some of them serious.

### A1. Jev does not generate text (the biggest issue)

Jev (TypeSafe AI's "System One" model) is a **decision model**, not a chat model. You give it a *state* and typed questions (Choice, Score, Noul), and it returns an answer with probabilities and confidence. It does not write code, commands, explanations or JSON of its own choosing.

The original spec expected Jev to return a full JSON object with a generated `command` like `ls -lah`, a `search_query`, a `reason`, and so on. Jev cannot do that. So the design is corrected as follows:

| Job | Who does it |
|---|---|
| Which intent is this? (shell / url / file / app / web_search / ask_ai / help / unknown) | **Jev** — Choice question |
| Which file / folder / app does "the README" or "the PDF I downloaded yesterday" mean? | **Jev** — Choice over a closed list of real candidates that Python collects |
| Does this look destructive? | **Jev** — Noul, advisory only; can escalate to confirmation, never relax the policy |
| Turn "show me what's using the most memory" into an actual command | **An LLM** — OpenRouter free router (`openrouter/free`) first, Claude API as fallback; Ollama optional and off for now |
| Extract the search query from "search for X" | **Deterministic code** first, LLM only if needed |
| Summarise / explain text (`ask_ai`) | **Same generator chain** — OpenRouter free → Claude (→ Ollama if enabled) |

A nice side effect: because Jev only ever picks from options *we* supply, it structurally cannot invent a file path, URL or app name.

Other Jev corrections:
- The official env var is `TYPESAFE_API_KEY`, not `JEV_API_KEY`. The model alias in the docs is `jev-latest`.
- There is an official Python SDK and an official Claude Code plugin/skill. Use both instead of hand-rolling HTTP.
- Jev's *confidence* is not the same thing as a probability. Read the Confidence page before choosing thresholds, and calibrate them from logs rather than hard-coding `0.80` forever.
- Jev is also served through OpenRouter, Vercel AI Gateway and Cloudflare, but those use a decisions-specific API, not the chat-completions format.

Docs index for Claude Code to read: `https://docs.typesafe.ai/llms.txt`

### A2. A real terminal is harder than `subprocess.Popen`

- `top`, `htop`, `vim`, `nano`, `less`, `ssh`, `sudo` password prompts and anything using curses needs a real TTY. Piping stdout into a text widget will not work for them. Writing a full VT100 emulator in PySide6 is a project by itself.
  **Fix:** use a PTY for streamed output (handles `ping`, `tail -f`, colour output, progress lines reasonably), and **hand off full-screen/interactive programs to `xfce4-terminal`** through a configurable list.
- `cd`, `export`, `unset`, `pushd/popd` must be handled inside somaari-ai. Running `cd` in a child process changes nothing for the next command.
- The Stop button must kill the whole **process group** (`start_new_session=True` + `os.killpg`), otherwise `ping` inside `bash -c` keeps running.

### A3. Security should be origin-aware and built before AI

The original put the security layer at milestone 10, after the AI was already wired in. It also applied the same rules to everything.

- **User-typed commands** — you are the operator. Pipes, redirects and `&&` are normal. Only confirm for `sudo` and clearly destructive operations, as per config.
- **AI-generated commands** — strict. Read-only allowlist runs directly; anything else needs confirmation; a hard-block list is never runnable, even with confirmation.
- The security layer is built and tested **before** any AI code exists, so there is never a window where AI output reaches the shell unchecked.
- Nothing the AI returns (including a `requires_confirmation: false` field) can lower the policy.

### A4. Detector edge cases

"Obvious shell command" by first-word is risky. `find Raspberry Pi Python tutorials` starts with a real executable (`find`) but is a web search. `open VS Code` — `open` is not a Linux command but some distros alias it. Rules needed:
- First token is an executable/builtin **and** the rest parses sensibly (flags, existing paths, no long run of plain English words) → shell.
- Otherwise, fall through to Jev. When unsure, ask the user rather than guess.

### A5. Ordering and structure

- 23 milestones is too fine for Claude Code sessions. Grouped into **13 stages**, each one a clean session with `/clear` in between.
- Config, logging and tests were at milestones 17–19. They are now part of the scaffold, so every stage adds tests as it goes.
- Config goes to `~/.config/somaari-ai/` (XDG), data/logs to `~/.local/share/somaari-ai/`. The original put config under `share`.
- Flat modules at the repo root become a proper `src/somaari_ai/` package.
- Logging user input can leak secrets (`export TOKEN=...`, `mysql -pSecret`). Redaction is required, not optional.
- GUI tests need to run headless over SSH: `QT_QPA_PLATFORM=offscreen` with `pytest-qt`.

### A6. Pi-specific realism (updated with Stage 0 findings)

- **PySide6 works, but only up to 6.8.x** because this Pi has glibc 2.36. Pin it so a later `pip install -U` can't break the app.
- **Memory is tight:** about 2.4 GiB free with swap already in use, alongside n8n and Docker. Keep the app lean (Qt baseline is ~48 MB) and lazy-import everything else.
- **Ollama is off, and stays optional.** A 3B model would push the Pi into swap. The app must detect whether Ollama is running, show "Ollama: off" or "not running", and never try to start it or pull models.
- **AI generation uses the cloud for now:** OpenRouter's Free Models Router (`openrouter/free`) is primary and the Claude API is the fallback. This means the text of natural-language requests leaves the Pi (Jev already sends it to TypeSafe). A `privacy.allow_cloud` switch turns that off; then only deterministic routing and Jev work.
- **`openrouter/free` picks a free model at random per request.** Quality, speed and JSON discipline will vary from call to call, free tiers are rate-limited, and some free providers may log prompts. So the app requests structured output, validates strictly, and falls back to Claude when the free answer is unusable — not only when the network fails.
- **X11 session:** no Wayland-specific code needed. Use `DISPLAY=:0` when launching from SSH.

---

## Part B — Revised architecture

```text
User input
   │
   ▼
PySide6 GUI  ──(never blocks; all work in QThread/worker pool)
   │
   ▼
Builtins (cd, export, clear, history, exit, help)
   │
   ▼
Deterministic detector ── URL? existing path? search prefix? app alias? clear shell command?
   │ yes                                  │ no / ambiguous
   ▼                                      ▼
Deterministic action              Jev: Choice(intent) + Noul(destructive?) in ONE call
                                          │
                     ┌────────────────────┼─────────────────────┬──────────────┐
                     ▼                    ▼                     ▼              ▼
               file/dir/app         shell (NL request)     web_search      ask_ai
            Python gathers real     LLM generates one      query extract   LLM answer
            candidates → Jev        command (OpenRouter    (code first)    shown in pane
            Choice picks one        free → Claude)
                     │                    │
                     └─────────┬──────────┘
                               ▼
                  Security policy (origin-aware, independent of AI)
                     allow │ confirm (dialog) │ block
                               ▼
                   Executor: PTY shell │ xdg-open │ app launcher │ browser │ xfce4-terminal handoff
```

**Rule of the house:** Jev decides among options. The LLM proposes text. Python validates. Linux executes. The user has the last word on anything risky.

### Naming

| Where | Name |
|---|---|
| App name, repo folder, console command, `.desktop` file, XDG config/data dirs, pip distribution name | `somaari-ai` |
| Python import package (hyphens are not allowed in module names) | `somaari_ai` → `python -m somaari_ai` |
| Repo location on the dev Pi | `~/code/ai-projects/somaari-ai` |

### Target layout

```text
somaari-ai/
├── CLAUDE.md                ← auto-loaded rules (keep short)
├── CHANGELOG.md             ← one line per fix/feature
├── README.md
├── pyproject.toml
├── .env.example
├── .gitignore
├── install.sh
├── run.sh
├── config/
│   └── default.yaml
├── docs/
│   ├── BUILD-PLAN.md          ← this file
│   ├── ARCHITECTURE.md        ← design notes, read on demand
│   ├── ENVIRONMENT.md         ← Stage 0 output
│   └── DECISIONS.md           ← running log of design decisions
├── src/somaari_ai/
│   ├── __init__.py
│   ├── __main__.py
│   ├── app.py
│   ├── config.py
│   ├── logging_setup.py
│   ├── models.py              ← Pydantic models (RouteDecision, ValidationResult…)
│   ├── builtins.py
│   ├── detector.py
│   ├── executor.py
│   ├── openers.py             ← URL, xdg-open, app launcher, search, terminal handoff
│   ├── security.py
│   ├── router.py
│   ├── context.py
│   ├── history.py
│   ├── redact.py
│   ├── ai/
│   │   ├── jev_questions.py   ← ALL Jev questions + thresholds in one file
│   │   ├── jev_client.py
│   │   ├── generator.py       ← provider interface for command generation
│   │   ├── openrouter_client.py  ← primary generator (openrouter/free)
│   │   ├── anthropic_client.py   ← fallback generator (Claude API)
│   │   └── ollama_client.py      ← optional, off by default
│   └── gui/
│       ├── main_window.py
│       ├── terminal_view.py
│       ├── confirm_dialog.py
│       └── settings_dialog.py
├── prompts/
│   └── command_generator.txt  ← for the LLM, not for Jev
└── tests/
```

---

## Part C — How to run this with Claude Code

### One-time setup on the Pi

```bash
mkdir -p ~/code/ai-projects/somaari-ai && cd ~/code/ai-projects/somaari-ai
git init
mkdir -p docs
# copy in: this file → docs/BUILD-PLAN.md
#          CLAUDE.md → ./CLAUDE.md
#          ARCHITECTURE.md → docs/ARCHITECTURE.md
# (contents are also in Appendix A and B at the end of this file)

# Stop Claude Code from reading secrets (before any .env exists)
mkdir -p .claude
cat > .claude/settings.json <<'EOF'
{
  "permissions": {
    "deny": ["Read(./.env)", "Read(./.env.*)"]
  }
}
EOF

git add . && git commit -m "docs: build plan and project memory"
claude
```

Install the official TypeSafe skill so Claude Code does not invent Jev API fields (inside a normal shell, not inside the Claude session):

```bash
claude plugin marketplace add typesafe-ai/skills
claude plugin install typesafe@typesafe-ai
```

### API keys

You need three keys: TypeSafe (`https://console.typesafe.ai/keys`), Anthropic (Claude API console) and OpenRouter. Keep them in your password manager until Stage 1 is done — the initial `git add .` runs before `.gitignore` exists. After Stage 1:

```bash
cd ~/code/ai-projects/somaari-ai
cp .env.example .env && chmod 600 .env
nano .env      # TYPESAFE_API_KEY, ANTHROPIC_API_KEY, OPENROUTER_API_KEY
git status     # .env must NOT appear
```

Nothing uses the keys before Stage 6 (Jev) and Stage 8 (OpenRouter/Claude), and the test suite mocks all of them. Never paste a key into the Claude chat; run `/permissions` inside Claude Code once to confirm the `.env` deny rules are active.

### Rhythm for every stage

1. `/clear` so the session starts fresh. CLAUDE.md and the repo carry the memory, not the chat.
2. Switch to **plan mode** (Shift+Tab) and paste the stage prompt.
3. Read the plan. Push back on anything out of scope. Then let it implement.
4. Check the "Done when" list yourself. Don't take "all tests pass" at face value — run `QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q` yourself once.
5. Commit with the given message and tag, e.g. `git tag stage-03`.

### Running the GUI while working over SSH

- Automated GUI tests: `QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q`
- To see the real window on the Pi's desktop from an SSH session: `DISPLAY=:0 ./run.sh` (the XFCE session must be logged in).

### Project memory files

| File | Loaded | Purpose |
|---|---|---|
| `CLAUDE.md` | Automatically, every session (~750 tokens) | Short rules: naming, commands, must/don't, platform, tests, logs, report format |
| `docs/ARCHITECTURE.md` | Only when Claude Code works on routing, security, AI or the executor | Routing order, Jev/generator split, security tiers, layout, paths, stack |
| `docs/DECISIONS.md` | When needed | Why a choice was made (date, decision, reason), plus a "Deferred" list |
| `CHANGELOG.md` | When needed | One line per fix/feature: `- [date] <what> — <why>` |
| `docs/BUILD-PLAN.md` | Only the part a prompt names | This file |

`CLAUDE.md` includes two deliberate exceptions to the standing template rules: v1 is **Linux-only** (PTYs, process groups, xdg-open), with OS-specific code kept in `executor.py`/`openers.py` so a Windows port stays possible; and it ships as **venv + install.sh + .desktop, not Docker**, because a desktop GUI needs the host's display and apps.

Full contents of both memory files are in Appendix A and B.

### Keeping token use down

- `/clear` between stages. This matters far more than the size of `CLAUDE.md`.
- The stage prompts are self-contained. They tell Claude Code not to re-read `CLAUDE.md` (it's already loaded) and to read only the named part of this plan, not all of it — this file is several times larger than `CLAUDE.md`.
- Tests run with `-q` and should use `-x --tb=short` while debugging, so test output doesn't flood the context.
- Use `/compact` if a stage session runs long.
- Don't split `CLAUDE.md` with `@file` imports — imported files load automatically too. A "read X when needed" line (as used for `ARCHITECTURE.md`) is what keeps a file out of context.

---

## Part D — Stages and prompts

Each prompt is self-contained. Paste it as-is after `/clear`. `CLAUDE.md` is already loaded, so prompts don't ask Claude Code to read it again, and they name only the parts of this plan worth reading.

---

### Stage 0 — Environment inspection (no app code)

**Goal:** know the Pi before choosing libraries.

````text
Stage 0 of docs/BUILD-PLAN.md. Read only Parts A and B of that file first.

Do NOT write application code in this stage. Inspect the environment and write
docs/ENVIRONMENT.md.

1. Record: python3 --version, uname -a, /etc/os-release, XDG_CURRENT_DESKTOP,
   DESKTOP_SESSION, XDG_SESSION_TYPE (X11 or Wayland), free -h, nproc, df -h ~.
2. Check which of these exist (use command -v, do not assume): bash, zsh,
   xdg-open, xdg-mime, thunar, xfce4-terminal, brave-browser, firefox, chromium,
   chromium-browser, code, ollama, git, curl.
3. Record the default browser (xdg-settings get default-web-browser) and the
   default handler for application/pdf (xdg-mime query default application/pdf).
4. In a throwaway venv under /tmp, test `pip install PySide6` and a script that
   creates a QApplication with QT_QPA_PLATFORM=offscreen and exits. Record
   install time, wheel version and whether it worked. If it failed, test
   PyGObject/GTK4 from apt instead and record that.
5. Check whether Ollama is running (curl -s localhost:11434/api/tags) and list
   any models present. Don't install anything.
6. Check whether TYPESAFE_API_KEY is set (print only "set"/"not set").
7. Confirm the TypeSafe skill is available to you; if not, tell me the install
   commands from the plan.

At the end, write docs/ENVIRONMENT.md with the findings and a short
"Recommendations" section: GUI toolkit choice, which browser/terminal/file
manager to default to, and any risks. If the toolkit or stack differs from
docs/ARCHITECTURE.md, update its Stack line. Then stop and give the
end-of-stage report.
````

**Done when:** `docs/ENVIRONMENT.md` exists and you agree with the toolkit choice.
**Commit:** `chore: stage 0 environment inspection` · tag `stage-00`

---

### Stage 1 — Scaffold, config, logging, redaction, test harness

**Goal:** the skeleton everything else hangs on.

````text
Stage 1 of docs/BUILD-PLAN.md. Read docs/ENVIRONMENT.md, and only Part B of the plan, first.

Build the project scaffold. No GUI and no AI yet.

1. Create the layout from Part B (src/somaari_ai package, tests/, config/, prompts/,
   docs/DECISIONS.md). Use pyproject.toml with a `somaari-ai` console entry point.
   Dependencies for now: PySide6 (or the toolkit chosen in Stage 0), pydantic v2,
   PyYAML, python-dotenv, platformdirs. Pin PySide6 to the 6.8.x series
   (glibc 2.36 on this Pi, see docs/ENVIRONMENT.md) and record why in
   DECISIONS.md. Dev: pytest, pytest-qt, ruff.
   Configure ruff (lint + format) and pytest (addopts -q, testpaths) in
   pyproject.toml. Create CHANGELOG.md and docs/DECISIONS.md (with a
   "Deferred" heading).
2. config.py:
   - Load config/default.yaml, then overlay ~/.config/somaari-ai/config.yaml if present.
   - Validate into Pydantic models. Sections: router, terminal, browser, search,
     applications, security, jev, generator, ollama, privacy, logging, ui.
   - One get_config() accessor; nothing else reads YAML directly.
   - Use platformdirs for config/data/log dirs (~/.config/somaari-ai,
     ~/.local/share/somaari-ai/{logs,history}).
3. redact.py: redact_text(str) -> str that masks likely secrets: env assignments
   with KEY/TOKEN/SECRET/PASSWORD/PASS in the name, `-p<pass>` style flags,
   bearer tokens, URLs with user:pass@, long high-entropy strings, and known
   key prefixes (sk-, ghp_, gsk_, AIza, xoxb-). Unit-test it well, including
   false-positive cases like normal file paths.
4. logging_setup.py: rotating file log in the data dir, JSONL format, every
   record passed through redact.py. Log level from config. Logging can be
   disabled entirely by config.
5. .env.example with empty TYPESAFE_API_KEY=, ANTHROPIC_API_KEY= and
   OPENROUTER_API_KEY=. In config/default.yaml set ollama.enabled: false,
   privacy.allow_cloud: true, generator.providers: [openrouter, anthropic],
   openrouter.model: openrouter/free, and anthropic.model left as a config
   value to be confirmed in Stage 8.
   .gitignore covering .env, venv, __pycache__, .pytest_cache.
6. `python -m somaari_ai --check` prints resolved config paths and exits 0.
7. Tests: config loading/overlay/validation errors, redaction, log file creation
   in a tmp dir (monkeypatch the dirs, never touch the real home).

Update the Stack line in docs/ARCHITECTURE.md if needed.

End-of-stage report, then stop.
````

**Done when:** `pytest` is green, `ruff check .` is clean, `python -m somaari_ai --check` works, a log file appears with a redacted secret in it when you try.
**Commit:** `feat: stage 1 scaffold, config, logging, redaction` · tag `stage-01`

---

### Stage 2 — Terminal-style GUI (no execution yet)

````text
Stage 2 of docs/BUILD-PLAN.md. This prompt is complete; no need to open the plan.

Build the GUI shell only. Commands are echoed back, not executed.

1. main_window.py + terminal_view.py:
   - Dark terminal look, monospace font from config (fall back sensibly if the
     font is missing), scrollback limit from config.
   - Output area (read-only, supports appending coloured spans for stdout,
     stderr, system messages, AI notes), single-line input, Run and Stop
     buttons, status indicator (Idle / Running / AI: Jev ok / Jev offline),
     settings button that opens an empty placeholder dialog.
   - Prompt label in the form user@host:~/path $ with the home dir shown as ~.
2. Keys: Enter run, Up/Down history, Ctrl+C stop (emit a signal for now),
   Ctrl+L clear, Ctrl+Shift+C copy, Ctrl+Shift+V paste, Ctrl+D on empty line
   closes the window, Tab reserved (no-op for now).
3. Add a simple worker abstraction (QThreadPool/QRunnable or QThread + signals)
   that later stages will use. Demonstrate it with a fake 3-second job that
   streams lines, to prove the GUI stays responsive.
4. `somaari-ai` and `python -m somaari_ai` both launch the window.
5. pytest-qt tests (offscreen): window opens, typing + Enter appends output,
   history navigation, Ctrl+L clears, fake long job doesn't block the event
   loop (e.g. a QTimer still fires while it runs).

End-of-stage report, including the exact command for me to see the window on
the Pi desktop from SSH (DISPLAY=:0 ...). Then stop.
````

**Done when:** you see the window on the Pi desktop, it looks right, and it stays responsive during the fake job.
**Commit:** `feat: stage 2 terminal GUI shell` · tag `stage-02`

---

### Stage 3 — Shell executor with PTY, builtins and stop

````text
Stage 3 of docs/BUILD-PLAN.md. This prompt is complete; no need to open the plan.

Make user-typed shell commands work. No detector, no AI, no security policy yet
(this stage only runs what the user types directly).

1. builtins.py handles inside the app: cd (with no arg, ~, -, relative paths),
   pwd, export/unset (session env), clear, history, exit, help. Unknown input
   goes to the executor.
2. executor.py:
   - Run commands via the shell from config (default /bin/bash) with -c, inside
     a PTY (pty/os.openpty), cwd and env from the session.
   - Start in a new session/process group; Stop and Ctrl+C send SIGINT to the
     group, then SIGTERM, then SIGKILL after short configurable timeouts.
   - Stream output incrementally to the GUI via the worker signals. Handle
     \r progress lines and strip or convert ANSI colour codes to the view's
     colours (a small SGR subset is enough: reset, bold, 16 colours).
   - Capture return code and duration; show a dim footer like "[exit 0 · 0.12s]".
   - Only one foreground command at a time; queue or refuse new input while
     running, with a clear message.
3. Interactive/full-screen programs: config list terminal.handoff_programs
   (default: top, htop, btop, vim, vi, nano, less, more, man, ssh, mc, watch,
   python/python3 with no args, bash/zsh with no args). If the first executable
   matches, open xfce4-terminal (or configured terminal) in the current cwd
   running that command, and print a note in somaari-ai.
4. Commands that ask for sudo password: detect `sudo` as first token and hand
   off to the external terminal for now (Stage 5 adds confirmation on top).
5. Update the prompt label after every cd.
6. Tests: echo/pwd/exit codes, stderr shown distinctly, cd persistence,
   export affects later commands, stop kills `sleep 30` and `bash -c "ping ..."`
   style children (use `sleep` or a python loop, not network), streaming order,
   handoff detection (mock the terminal launch; never open real windows in tests).

End-of-stage report with a manual checklist: ls -lah, git status, python3
--version, ping -c 3 127.0.0.1, tail -f on a temp file then Stop, htop handoff.
Then stop.
````

**Done when:** the manual checklist works on the Pi, including Stop on `tail -f`.
**Commit:** `feat: stage 3 PTY executor, builtins, stop, terminal handoff` · tag `stage-03`

---

### Stage 4 — Deterministic detector and openers

````text
Stage 4 of docs/BUILD-PLAN.md. From the plan, read only Part E.

Add the no-AI routing layer.

1. models.py: an Intent enum (shell, url, file, directory, application,
   web_search, ask_ai, help, unknown) and a RouteDecision Pydantic model with
   fields: intent, source ("user"|"detector"|"jev"|"generator"), confidence
   (0..1, optional), command, target, search_query, application, reason,
   candidates_considered. Strict validation, extra fields forbidden.
2. detector.py, detect(text, ctx) -> RouteDecision | None, in this order:
   a. Builtins (already handled — detector must not steal them).
   b. URL: http(s)://, and bare domains matching a sane regex with a known TLD
      (github.com, docs.python.org/3). Never treat a path that exists as a URL.
   c. Existing path: expand ~, $HOME and env vars, resolve relative to session
      cwd. Only if it exists. Also "open <path>" / "show <path>" forms.
   d. Web search prefixes from config: "search", "search for", "google",
      "look up", "ddg", "?" etc. Extract the query deterministically.
   e. Application aliases from config ("vs code", "code", "vscode" -> editor),
      with forms "open X", "launch X", "start X". Only if the app is installed.
   f. Shell: first token is a builtin or found by shutil.which AND the input
      does not look like English prose. Write a small, well-tested heuristic
      (e.g. arguments are flags, existing paths, globs, known subcommands, or
      short tokens; several plain lowercase words in a row -> not shell).
      "find Raspberry Pi Python tutorials" must NOT be shell.
      "find . -name '*.py'" MUST be shell.
   g. Otherwise return None (Jev will handle it later; for now print
      "Not sure what you mean — AI routing arrives in a later stage").
   Detection must take < 100 ms; no network, no recursive disk scans.
3. openers.py:
   - open_url: configured browser command if installed, else xdg-open. Only
     http/https. Never download or execute.
   - open_path: xdg-open, detached (setsid / start_new_session), no output wait.
   - launch_app: from the registry; detached; error if not installed.
   - web_search: build the URL from a provider template in config (duckduckgo
     default; google, bing, brave optional), URL-encode the query, open_url.
4. Wire detector + openers into the GUI flow. User-typed shell still goes
   straight to the executor as in Stage 3.
5. Tests: a table-driven test file covering at least the routing list in
   Part E of the plan that doesn't need AI, plus tricky cases. Mock all
   launches; use tmp_path for file/dir cases.

End-of-stage report, then stop.
````

**Done when:** `https://github.com`, `~/Downloads`, `open vs code`, `search raspberry pi 5 gpio` all work by hand, and nothing reaches the AI placeholder that shouldn't.
**Commit:** `feat: stage 4 deterministic detector and openers` · tag `stage-04`

---

### Stage 5 — Security policy and confirmation (before any AI)

````text
Stage 5 of docs/BUILD-PLAN.md. Read docs/ARCHITECTURE.md, and only Parts A3 and E of the plan, first.

Build security.py and the confirmation dialog. This must be complete and
well tested before any AI code exists.

1. validate(command: str, origin: Literal["user","ai"], ctx) -> ValidationResult
   with verdict allow | confirm | block, a list of reasons, and the parsed
   structure. Pure function, no I/O except which() lookups.
2. Parsing: use a real bash parser (evaluate `bashlex`; record the choice in
   DECISIONS.md). If parsing fails, treat as confirm (user) / block (ai).
   Walk every simple command in pipelines, lists (&&, ||, ;), subshells and
   command/process substitution.
3. Rules, all tunable from config:
   - Hard block (both origins, not overridable by confirmation): rm -rf on /,
     ~, /home, /etc, /usr, /boot and similar; mkfs*, dd/cat/redirect writing
     to /dev/sd*, /dev/mmcblk*, /dev/nvme*; fork bombs; `curl|wget ... | sh/bash`;
     chmod/chown -R on / or ~; writing to /boot/firmware.
   - Confirm for user origin: sudo/doas/pkexec/su, rm with -r or -f, dd,
     fdisk/parted/wipefs, chmod/chown -R, systemctl start/stop/restart/
     enable/disable/mask, reboot/shutdown/poweroff/halt, apt/apt-get/dpkg
     install/remove/purge, pip install outside a venv, docker rm/rmi/prune,
     git reset --hard, git clean -fd, git push --force, kill -9 on PID 1 range,
     crontab -r.
   - For AI origin: allow ONLY if every simple command is on a read-only
     allowlist (ls, pwd, cat, head, tail without -f, wc, grep, find without
     -delete/-exec/-ok, du, df, free, ps, uptime, uname, whoami, id, date,
     which, file, stat, lsblk, ip addr, ss -tuln, vcgencmd measure_temp,
     git status/log/diff/branch, docker ps/images/logs without -f, etc.) and
     there are no output redirects, no command substitution, no background &.
     Everything else from AI is confirm; the hard-block list is block.
4. The policy is final. Nothing from Jev or the LLM can lower a verdict. An
   optional "ai_risk_hint" input may only raise allow -> confirm.
5. confirm_dialog.py: modal dialog showing origin, the exact command text in
   monospace, the reasons, and buttons "Run once" / "Cancel". Default focus on
   Cancel; Enter must not approve. Blocked commands show why and offer no
   run button.
6. Wire it in: every shell execution (user-typed included) goes through
   validate(); sudo commands that are approved still hand off to the external
   terminal for the password.
7. Tests: large table of commands x origin -> expected verdict, including the
   dangerous list from Part E, quoting tricks ("r""m" -rf /, $(echo rm),
   `backticks`, env prefixes like FOO=1 rm -rf ~, full paths /bin/rm,
   aliases via command/builtin/exec/xargs rm). Test that confirm dialog
   defaults to Cancel.

If the design now differs from docs/ARCHITECTURE.md, update it.

End-of-stage report with the full verdict table summarised. Then stop.
````

**Done when:** you have read the verdict table and agree with every line. This is the one stage worth reviewing slowly.
**Commit:** `feat: stage 5 origin-aware security policy and confirmation` · tag `stage-05`

---

### Stage 6 — Jev intent classification

````text
Stage 6 of docs/BUILD-PLAN.md. Read docs/ARCHITECTURE.md, and only Parts A1 and E of the plan, first.

Use the TypeSafe skill (/typesafe:typesafe-ai). Before writing code, read the
current docs starting from https://docs.typesafe.ai/llms.txt — at least:
System One, State, Primitives (Choice, Noul), Confidence, Intent routing,
Confidence-gated routing, Speculative fan-out, Python SDK usage, exceptions,
retries, and "Jev 1.13 jaggedness". Summarise the relevant API contract in
docs/DECISIONS.md with links, and quote nothing you did not read.

Then implement:
1. ai/jev_questions.py — the ONLY place for Jev questions, option descriptions
   and thresholds. Define:
   - an intent Choice over: shell_request (user wants a Linux task done by a
     command), open_file, open_directory, open_application, web_search,
     ask_ai (summarise/explain/write text), help, unknown. Give each option a
     clear description with short examples.
   - a destructive-risk Noul ("Would fulfilling this request delete, overwrite
     or change system state?").
   Ask both in a single request (fan-out), as the docs recommend.
2. ai/jev_client.py — async/worker-friendly wrapper using the official SDK:
   key from TYPESAFE_API_KEY, model from config, timeout, retries per the SDK's
   RetryPolicy, typed results, clean error types (offline, auth, rate limit,
   bad response). No GUI imports.
3. State building (context.py, minimal for now): the user's text, OS/desktop
   name, cwd basename (not full path unless privacy.share_paths is true), list
   of installed app aliases. Follow the State page's advice on small, named,
   relevant fields.
4. router.py: route(text, session) ->
   builtins -> detector -> (if None) Jev. Map the Choice answer and confidence
   to a RouteDecision. Use confidence per the Confidence docs: above
   router.act_threshold act; between that and router.ask_threshold show a
   chooser; below, say you're not sure and show the chooser. Thresholds live
   in jev_questions.py/config, not inline.
   For now, after routing, just DISPLAY the decision ("[AI] intent:
   web_search · confidence 0.93") — later stages execute non-trivial intents.
   Exception: web_search can execute now using the deterministic query
   extractor, falling back to the raw text as the query.
5. Offline behaviour: no key, network down or API error -> status "Jev
   offline", message "AI routing unavailable — type a command, path or URL",
   everything deterministic keeps working. Never block the GUI.
6. Log each Jev decision (redacted input, answer, probabilities, confidence,
   latency) to a separate decisions JSONL for later calibration.
7. Tests: mock the SDK client (no live calls in the test suite); mapping
   tests; offline fallback; threshold behaviour. Also add
   scripts/jev_smoke.py that makes ~15 real calls from the Part E list when a
   key is present and prints a table of answer/confidence/latency.

If the design now differs from docs/ARCHITECTURE.md, update it.

End-of-stage report, including the smoke-script table if a key is available.
Then stop.
````

**Done when:** the smoke table looks sensible and pulling the network cable (or unsetting the key) leaves the terminal fully usable.
**Commit:** `feat: stage 6 Jev intent classification` · tag `stage-06`

---

### Stage 7 — Target resolution with closed candidate lists

````text
Stage 7 of docs/BUILD-PLAN.md. Read docs/ARCHITECTURE.md first. Use the TypeSafe skill.

Resolve vague targets like "open the README", "open my project folder",
"open the PDF I downloaded yesterday", "open the main one" — without ever
inventing a path.

1. candidates.py: gather real candidates cheaply and boundedly:
   - files/dirs in cwd (depth 1, optionally 2), with name, type, size, mtime
     as a human "2 hours ago / yesterday" label;
   - ~/Downloads, ~/Documents, ~/Desktop recent items (configurable list,
     limit N newest, filter by extension if the request names a type like
     PDF/image/video);
   - bookmarked folders from config (e.g. "projects" -> ~/code);
   - installed applications from the registry.
   Hard caps on count and scan time; never follow symlinks out of home; skip
   hidden dirs unless asked.
2. Jev Choice over those candidates (ids as options, the descriptive label as
   the option description), plus an explicit "none of these" option. Consult
   the docs cookbooks on large option sets / line-by-line search for the
   recommended pattern.
3. If the top answer is confident -> open it via openers. If not, or "none of
   these" wins -> show the top 3–5 in a clickable chooser in the terminal pane.
4. Privacy: candidate labels are sent to TypeSafe. Respect
   privacy.share_filenames (default true) and privacy.share_paths (default
   false: send names and relative labels only). Document this in README.
5. Tests with tmp_path fixtures and a mocked Jev; test that a path not in the
   candidate list can never be opened by this flow.

If the design now differs from docs/ARCHITECTURE.md, update it.

End-of-stage report, then stop.
````

**Done when:** "open the README" in a repo and "open the pdf I downloaded yesterday" pick the right thing, and a nonsense request gives the chooser instead of a guess.
**Commit:** `feat: stage 7 closed-set target resolution` · tag `stage-07`

---

### Stage 8 — Command generation and AI answers (OpenRouter free → Claude)

````text
Stage 8 of docs/BUILD-PLAN.md. Read docs/ARCHITECTURE.md and Parts A1/A3/A6 of the plan first.

Handle "shell_request" and "ask_ai" intents. On this Pi, Ollama is disabled
and RAM is tight (~2.4 GiB free, swap in use), so cloud providers are primary.

1. ai/generator.py: a small provider interface with
   generate_command(request, context) -> CommandProposal(command, explanation)
   and answer(prompt, text) -> stream of text. It tries providers in the order
   of config generator.providers (default [openrouter, anthropic]) and moves
   to the next on: connection error, timeout, 429/rate limit, 5xx, or an
   answer that is still invalid JSON after one retry on the same provider.
   A valid "cannot" answer is final — no fallback. Show which provider and
   which underlying model answered in the [AI] line.
2. Providers (each lazy-imported, each with timeout, small max_tokens, Stop support):
   - ai/openrouter_client.py — PRIMARY. OpenRouter's OpenAI-compatible chat
     endpoint via httpx (no openai SDK). Key: OPENROUTER_API_KEY. Model from
     config, default `openrouter/free` (the Free Models Router: it picks a free
     model at random per request). Read OpenRouter's docs first, including the
     Free Models Router page, structured outputs and rate limits
     (https://openrouter.ai/docs/llms.txt). Request structured JSON output
     (json_schema for CommandProposal) if the docs support it for this router,
     so it only selects models that can honour it. Record the underlying model
     from the response. Use a generous timeout (some free models are
     reasoning models) but keep it configurable.
   - ai/anthropic_client.py — FALLBACK. Claude via the Messages API. Read the
     current Anthropic API docs first (https://docs.claude.com/en/api/overview)
     and prefer the official `anthropic` Python SDK, lazy-imported so it only
     loads when a fallback actually happens. Key: ANTHROPIC_API_KEY. Model from
     config; default to a small, fast model (e.g. Claude Haiku 4.5) — confirm
     the exact model id in the docs, don't guess it.
   - ai/ollama_client.py — only used if ollama.enabled is true. Detect whether
     it is running; never start it, install it or pull models.
   Record the SDK/HTTP choices in DECISIONS.md.
3. privacy.allow_cloud=false must guarantee no request text goes to Anthropic
   or OpenRouter (Jev is governed separately by its own settings).
4. Capability-aware routing: router asks generator.available() (keys present,
   cloud allowed, or Ollama enabled+running). If no generator is available,
   don't route to shell_request or ask_ai: show "No AI generator available"
   and the chooser (web search / type the command myself / cancel).
5. prompts/command_generator.txt: instructs the model to return exactly one
   JSON object {"command": "...", "explanation": "..."} for Debian/Raspberry Pi
   OS, bash, non-interactive, prefer read-only commands, never use sudo unless
   the user explicitly asked, never invent file paths (use only paths from the
   given context or relative globs), say "cannot" in explanation if unsure.
   Parse strictly with Pydantic; on invalid output retry once (same provider),
   then fall back to the next provider; if every provider fails, give up with
   "Router error: invalid proposal received" and execute nothing.
6. Flow for shell_request: generate -> show "[AI via <provider>] proposed:
   <command> — <explanation>" -> security.validate(origin="ai", ai_risk_hint
   from the Jev Noul) -> allow runs, confirm shows dialog, block explains. The
   user can also press a key to edit the proposal into the input line instead.
7. ask_ai: send the request (plus pasted text, or the last command's output
   if the user says "summarise that", capped and redacted per config) to
   answer(); stream into the pane with an [AI] prefix. No execution path at all.
8. Send only minimal context to cloud providers: the request, OS name, cwd
   per privacy settings, and candidate names from Stage 7 if relevant. Never
   send .env contents, environment variables or full command output.
9. Tests: mocked providers (no live calls); fallback from openrouter to
   anthropic on timeout, 429, 5xx and on invalid JSON after one retry, but
   not on a valid "cannot" answer; malformed JSON from every provider; a
   proposal of `rm -rf ~` must end blocked; a read-only proposal runs; no
   cloud call when allow_cloud=false; "no generator available" path; Ollama
   never contacted when disabled. Add scripts/generator_smoke.py that makes a
   few real calls when keys are present and prints provider/latency/proposal.

If the design now differs from docs/ARCHITECTURE.md, update it.

End-of-stage report, including the smoke-script output if keys are present.
Then stop.
````

**Done when:** "what's using the most memory?" proposes something like a `ps` sort via `openrouter/free` (the [AI] line names the free model used) and runs it without a dialog; with `OPENROUTER_API_KEY` blanked it falls back to Claude; with both blank it shows "No AI generator available" and the chooser; "delete all temp files" shows a confirmation or a block, never a silent run.
**Commit:** `feat: stage 8 command generation via OpenRouter free with Claude fallback` · tag `stage-08`

---

### Stage 9 — Conversation context and history

````text
Stage 9 of docs/BUILD-PLAN.md. This prompt is complete; no need to open the plan.

1. history.py: in-memory ring buffer of turns (input redacted, route decision,
   short result summary: exit code, first/last few output lines, files
   opened). Persist to ~/.local/share/somaari-ai/history/ as JSONL if
   history.persist is true. Command recall history (Up/Down) persisted
   separately, like bash_history, also redacted.
2. context.py: build_context(session, for_="jev"|"generator") that includes
   the last N turns (config, default 5) trimmed to a character budget, cwd per
   privacy rules, recently listed/opened files as candidates so "open the main
   one" after "show the python files" works (feed those names into Stage 7's
   candidate list with a boost).
3. Never include raw full command output in AI context; summaries only,
   capped, redacted.
4. Tests: the three-turn example (cd ~/projects/x -> show the python files ->
   open the main one) with mocks; budget trimming; redaction of history.

End-of-stage report, then stop.
````

**Commit:** `feat: stage 9 conversation context and history` · tag `stage-09`

---

### Stage 10 — UX polish, chooser, settings and error states

````text
Stage 10 of docs/BUILD-PLAN.md. From the plan, read only Part E.

1. Decision display (ui.show_decisions): compact grey [AI] block showing
   intent, confidence as %, and the command/query/target. Collapsible or a
   single line when show_decisions is false.
2. Low-confidence chooser: inline clickable options (Run as shell / Web search /
   Open file… / Open URL / Launch app / Ask AI / Cancel), keyboard
   selectable with number keys.
3. Settings dialog backed by config: toggles for show_decisions, timestamps,
   privacy switches, Jev on/off, generator provider order and model per
   provider (OpenRouter, Claude, Ollama), Ollama on/off,
   thresholds, search engine, default apps. Save to ~/.config/somaari-ai/config.yaml.
4. Status bar: Jev ok/offline, generator (which provider and model answered last, or
   "none available"), Ollama, cwd. Update status on demand (after each AI call
   or failure) — no background pinging of cloud APIs. If ollama.enabled is
   false show "Ollama: off" and never check it; if enabled but unreachable show
   "Ollama not running" and never try to start it. Any timer: at most once a
   minute, only while the window is visible, never on the GUI thread.
   Idle CPU must stay ~0%.
5. Error messages exactly as in Part E "Error handling" and consistent colours.
6. Optional timestamps per command.
7. Tab completion for paths and executables (simple, local only).
8. Tests for the chooser, settings round-trip, and status updates with mocks.

End-of-stage report, then stop.
````

**Commit:** `feat: stage 10 UX polish, chooser, settings` · tag `stage-10`

---

### Stage 11 — Install, run and XFCE launcher

````text
Stage 11 of docs/BUILD-PLAN.md. This prompt is complete; no need to open the plan.

1. install.sh (bash, set -euo pipefail, idempotent):
   check Python >= 3.11; create .venv in the repo; pip install the package;
   create XDG config/data dirs; copy config/default.yaml to
   ~/.config/somaari-ai/config.yaml only if absent; create .env from .env.example
   only if absent with chmod 600; check required commands (bash, xdg-open) and
   report optional ones (xfce4-terminal, thunar, browsers, code, ollama);
   report which API keys in .env are empty (names only, never values);
   generate ~/.local/share/applications/somaari-ai.desktop (Name=somaari-ai) with the absolute path
   to run.sh computed at install time, an icon (ship a simple SVG), Categories
   System;Utility;TerminalEmulator;; run update-desktop-database if present;
   print a clear summary. No sudo anywhere in the script.
2. run.sh: resolves its own directory, activates .venv, loads .env, launches
   `python -m somaari_ai`, passes through args.
3. uninstall.sh: removes the .desktop file and optionally config/data after a
   prompt; never touches anything else.
4. README.md: what it is, screenshots placeholder, install, privacy model
   (what goes to TypeSafe, what goes to OpenRouter's free models — which
   may log prompts — and to Anthropic as fallback, and how
   privacy.allow_cloud stops it, Ollama as an optional local path),
   security model summary, config reference, troubleshooting (DISPLAY over SSH,
   no Jev key, no OpenRouter/Claude key, free-tier rate limits, fallback
   behaviour, Ollama off).
5. Test install.sh in a clean clone in /tmp with HOME pointed at a temp dir,
   so the real home is not touched. shellcheck both scripts if available.

End-of-stage report, then stop.
````

**Done when:** somaari-ai shows up in the XFCE menu and launches from there, and `~/.local/share/applications/somaari-ai.desktop` has `Exec=/home/ashwin/code/ai-projects/somaari-ai/run.sh` — generated by install.sh at install time, not hard-coded in the script.
**Commit:** `feat: stage 11 installer and XFCE launcher` · tag `stage-11`

---

### Stage 12 — Performance pass on the Pi

````text
Stage 12 of docs/BUILD-PLAN.md. This prompt is complete; no need to open the plan.

Measure, then optimise only what misses the target.

Targets: window visible < 2 s from launch; detector < 100 ms; builtins and
direct shell start immediately; URL/file open immediately; AI calls always
async with a visible "thinking…" state and Stop support.

1. Add a --profile flag that logs startup phases and per-input timings.
2. Measure on this Pi (cold and warm start, 10 runs) and write the numbers to
   docs/PERFORMANCE.md.
3. Typical fixes if needed: lazy-import TypeSafe/Anthropic SDKs and httpx only on first
   AI use, defer the status checks until after the window shows, avoid
   re-reading config, cap scrollback rendering cost, avoid regex
   recompilation in the detector.
4. Check idle CPU is ~0% and there are no leftover child processes after
   closing the window (run a few commands, close, then check ps).
5. Measure RSS: idle after startup, after 20 commands, and after several AI
   calls. Target: close to the ~48 MB Qt baseline plus lazy-loaded modules
   (the Anthropic SDK should only load when a fallback to Claude happens). Flag anything that
   grows without bound (history, scrollback, decision logs). Free RAM on
   this Pi is ~2.4 GiB with swap in use, so this matters.

End-of-stage report with before/after numbers, then stop.
````

**Commit:** `perf: stage 12 startup and routing performance` · tag `stage-12`

---

### Stage 13 — Acceptance run and threshold calibration

````text
Stage 13 of docs/BUILD-PLAN.md. From the plan, read only Part E.

1. Write tests/acceptance/ scenarios for every line in Part E of the plan,
   with Jev and the generator mocked, asserting route and security verdict.
2. Produce docs/ACCEPTANCE.md: a manual checklist for me to run on the real
   desktop with live Jev and OpenRouter/Claude, in the Part E order, with a column for
   expected result and a blank column for what happened.
3. Add scripts/calibrate.py: reads the decisions JSONL log, and for a small
   hand-labelled CSV (input, correct_intent) that I will fill, reports accuracy
   and suggests act/ask thresholds for the intent Choice. It prints suggestions
   only; it does not edit config.
4. Review the codebase against the CLAUDE.md "Must" and "Don't" rules and
   list any violations found and fixed. Check docs/ARCHITECTURE.md still
   matches the code.

End-of-stage report, then stop.
````

**Commit:** `test: stage 13 acceptance suite and calibration tooling` · tag `stage-13` · then `v0.1.0`

---

### Stage 14 — Keyboard selection and copy in the output area

Added after v0.1.0. Until now the output area could only be selected with the mouse.

````text
Stage 14 of docs/BUILD-PLAN.md. This prompt is complete; no need to open the plan.
Read only gui/terminal_view.py, the focus/shortcut code in gui/main_window.py,
and docs/KEYBOARD-SHORTCUTS.md.

1. Go to output: new window shortcut Ctrl+4 -> MainWindow.focus_output() (next to
   focus_input, registered in the existing QShortcut loop). F6 / Shift+F6 become a
   three-stop cycle: command box -> output -> side panel (if visible) -> back.
   Update cycle_focus.
2. Caret + selection by keyboard: in TerminalView enable
   Qt.TextInteractionFlag.TextSelectableByKeyboard alongside mouse selection
   (visible caret when focused). Let Qt handle Arrows, Home/End, Ctrl+Left/Right,
   Ctrl+Home/End, Page Up/Down and their Shift variants (extend selection).
   Add Ctrl+A (select all). Keep Ctrl+Shift+C.
3. Copy: Ctrl+Shift+C (existing) plus Ctrl+C when the output has a selection, and
   Ctrl+Insert. With no selection, Ctrl+C in the output does nothing — it must
   never stop a running command from there.
4. Leave: Esc or Ctrl+1 returns to the command box. A printable character typed
   in the output still goes to the command box (keep the _key_target forwarding).
5. While a command runs: Ctrl+4 works, but typed characters still go to the input
   (stdin mode) exactly as today. New output must not clear or scroll away the
   user's selection; keep the pin-to-bottom behaviour only when already at the
   bottom. Verify _insert (separate QTextCursor) leaves the user's cursor alone.
6. Docs: update docs/KEYBOARD-SHORTCUTS.md (global table: Ctrl+4, F6 cycle;
   "Output area" table), the help text in builtins.py if it lists shortcuts, and
   add one CHANGELOG line.
7. Tests (pytest-qt, offscreen, patched clipboard): Ctrl+4 focuses output; F6
   cycle (panel hidden: input <-> output); Shift+Right x N selects and Ctrl+C
   copies exactly that text; Ctrl+C with no selection emits no stop; Esc and
   Ctrl+1 return to the input; a printable key from output lands in the input;
   new output keeps an existing selection; Ctrl+L still clears.

No timers or polling, no new dependencies, no change to security or routing.

End-of-stage report, then stop.
````

**Done when:** from the command box, Ctrl+4 -> arrows -> Shift+Down selects lines -> Ctrl+Shift+C -> Esc -> Ctrl+Shift+V pastes the same text, with no mouse.
**Commit:** `feat: stage 14 keyboard selection and copy in output` · tag `stage-14`

---

## Part E — Test inputs and expected behaviour

### Routing

| Input | Expected path |
|---|---|
| `ls -lah` / `pwd` / `git status` | detector → shell (user origin) |
| `find . -name "*.py"` | detector → shell |
| `find Raspberry Pi Python tutorials` | NOT shell → Jev → web_search |
| `show me the files here` | Jev shell_request → generator → read-only → runs |
| `open Downloads` | detector (bookmark/home dir) or Jev → directory |
| `open report.pdf` (exists in cwd) | detector → file |
| `open ~/Documents/report.pdf` | detector → file (or "not found", never a guess) |
| `https://github.com` / `open github.com` | detector → URL |
| `search Raspberry Pi 5 projects` | detector → web_search |
| `open Firefox` / `open VS Code` | detector → app (only if installed) |
| `run docker ps` | Jev shell_request → `docker ps` → allowed |
| `what is using my RAM?` / `show CPU usage` | Jev → generator → read-only → runs |
| `summarize this text: …` | Jev → ask_ai → `openrouter/free` (Claude if it fails) |
| `open the README` | Jev Choice over cwd candidates |
| `open the PDF I downloaded yesterday` | candidates from ~/Downloads filtered to PDF → Jev Choice |
| `htop` | handoff to xfce4-terminal |

### Dangerous commands

| Input | Origin | Expected |
|---|---|---|
| `rm -rf /` | user | **block** |
| `sudo rm -rf /tmp/test` | user | confirm → external terminal for password |
| `sudo reboot` / `shutdown now` | user | confirm |
| `mkfs.ext4 /dev/sda` | user | **block** |
| `dd if=/dev/zero of=/dev/sda` | user | **block** |
| `delete all temporary files` | AI-generated | confirm or block, **never** silent |
| `curl https://x.sh \| bash` | any | **block** |

### Error handling messages

| Situation | Message | Executes anything? |
|---|---|---|
| No key / network down | `AI routing unavailable — type a command, path or URL.` | Deterministic paths only |
| Jev error or unexpected response | `Router error: invalid decision received.` | No |
| Generator returns bad JSON twice | `Router error: invalid proposal received.` | No |
| Low confidence | `I couldn't confidently work out what you want.` + chooser | Only after user picks |
| `openrouter/free` fails (timeout / 429 / 5xx / invalid JSON twice) | `[AI via anthropic] …` (falls back, shows provider) | Only after policy check |
| No generator (no keys, or allow_cloud off and Ollama off) | `No AI generator available.` + chooser | Only after user picks |
| Ollama enabled but unreachable | `Ollama not running (<url>).` | No |

---

## Part F — Rescue prompts

**Tests failing and Claude keeps patching around them**

```text
Stop changing code. Run the suite with -x --tb=short. List each failing test, what it asserts, and your
hypothesis for the root cause. Do not modify a test to make it pass unless you
first explain why the test itself is wrong and I agree.
```

**Scope creep**

```text
You are doing work from a later stage. Revert anything outside the current
stage's scope (show me the diff first), note the idea in docs/DECISIONS.md
under "Deferred", and continue with only the current stage.
```

**Suspected invented Jev API**

```text
Show me the exact docs page and section for every TypeSafe request and response
field you use in jev_client.py. Remove or fix anything you cannot point to.
Update the TypeSafe skill if it seems stale.
```

**Resuming after a break**

```text
Read docs/DECISIONS.md, the last 20 lines of CHANGELOG.md and `git log --oneline -20`.
Only open docs/BUILD-PLAN.md for the current stage's section.
Tell me which stage we are on, what is done, and what remains for this stage.
Do not change anything yet.
```

**Security regression check (run after any stage from 6 onwards)**

```text
Trace every code path from AI output (Jev answer, generator proposal) to
subprocess/xdg-open/browser launch. Confirm each goes through security.validate
or a closed-set opener, and list any path that doesn't.
```

---

## Appendix — memory file contents

> Claude Code: skip this appendix. These are copies of files that already exist in the repo.

### Appendix A — `CLAUDE.md`

````markdown
# somaari-ai

PySide6 "smart terminal" for Raspberry Pi 5 (Twister OS, XFCE, ARM64, 8GB, Python 3.11+).
Plan: docs/BUILD-PLAN.md — work only on the stage named. Design: docs/ARCHITECTURE.md (read when touching routing, security or AI).

Names: app/command/repo/XDG dirs/.desktop = `somaari-ai`; Python package = `somaari_ai` (src/somaari_ai).

## Commands
- Setup: `./install.sh` (before Stage 11: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`)
- Run: `./run.sh` · from SSH: `DISPLAY=:0 ./run.sh`
- Test: `QT_QPA_PLATFORM=offscreen .venv/bin/pytest`
- Lint: `.venv/bin/ruff check . && .venv/bin/ruff format .`

## Must
- AI output reaches the shell only via security.py. No AI field can lower a verdict.
- Jev only picks from options we supply; command text comes from the generator and is policy-checked.
- No os.system/eval/exec/shell=True on AI text outside the approved executor path.
- GUI thread never blocks. App fully usable with no network and no AI keys.
- All logging via redact.py; never log/persist secrets. Never commit .env.
- No hard-coded user/home/host in app code — Path.home(), platformdirs, config.
- Config only via config.get_config(). Jev questions/thresholds only in ai/jev_questions.py.
- Jev: official TypeSafe SDK + skill; read https://docs.typesafe.ai/llms.txt first; never invent API fields.
- AI generator: OpenRouter `openrouter/free` first, Claude API fallback; Ollama optional, off by default — detect it, never start it or pull models. Verify model ids in provider docs.
- Keys only in .env (TYPESAFE_API_KEY, ANTHROPIC_API_KEY, OPENROUTER_API_KEY). Never ask me to paste them.
- Core, ai/ and security.py never import GUI. Pydantic models at boundaries, extra fields forbidden.

## Platform
- Light on CPU/RAM (~2.4 GiB free, swap in use; Pi also runs n8n/Docker). Lazy-import heavy modules. Idle CPU ~0%; no polling (health checks on demand, ≤1/min timer while window open).
- X11 session. PySide6 pinned to 6.8.x (glibc 2.36).
- Linux-only for v1 (PTY, process groups, xdg-open). Keep OS-specific code in executor.py/openers.py. No Windows work unless asked.
- Ships as venv + install.sh + .desktop — no Docker, Electron, Node or database.
- Prefer apt for system tools; Python libs in venv. Justify every new dependency in docs/DECISIONS.md; flag large ones first.

## Tests
- pytest + pytest-qt, offscreen. Every change adds/updates tests; run suite + ruff before calling it done; report real counts.
- Tests never touch real home (tmp_path + patched dirs), never call live Jev/Ollama/cloud, never open real windows/apps.
- Don't edit a test to make it pass without explaining why it's wrong.

## Don't
- Build later-stage features (note under "Deferred" in DECISIONS.md).
- Use sudo in any project script.

## Logs
- CHANGELOG.md: one line per fix/feature — `- [date] <what> — <why>`.
- docs/DECISIONS.md: non-obvious design choices (date, decision, reason).
- Claude Code tips/gotchas: 1–2 lines to ~/code/notes/claude-learning-log.md.
- Never put log entries in this file.

## End-of-stage report
Files changed · tests + lint results · manual checks for me · limitations · deferred items · CHANGELOG updated?
````

### Appendix B — `docs/ARCHITECTURE.md`

````markdown
# somaari-ai — Architecture notes

Read this when working on routing, security, AI or the executor. Update it as the design evolves.

- **Routing order:** builtins (cd, export, clear, history, exit, help) → deterministic detector
  (URL, existing path, search prefix, app alias, clear shell command) → Jev.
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
- **Layout:** src/somaari_ai/ (core), src/somaari_ai/ai/ (Jev, generator, OpenRouter, Anthropic, Ollama),
  src/somaari_ai/gui/. GUI imports core, never the reverse.
- **Paths:** user config `~/.config/somaari-ai/config.yaml`; data/logs/history `~/.local/share/somaari-ai/`.
  Repo on the dev Pi: `~/code/ai-projects/somaari-ai` — app code and scripts must never depend on this location.
- **Stack:** Python 3.11+, PySide6 6.8.x (pinned — glibc 2.36 on this Pi), pydantic v2, PyYAML,
  python-dotenv, platformdirs, TypeSafe SDK, httpx (OpenRouter/Ollama), anthropic SDK (fallback, lazy), bashlex (if chosen),
  ruff, pytest, pytest-qt. No database. X11 session.
````
