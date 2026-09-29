# somaari-ai

A smart terminal for the Raspberry Pi 5 (PySide6, X11/XFCE). Type what you'd type in a terminal —
commands, paths, URLs — or plain English ("open the PDF I downloaded yesterday", "how much disk
is free?"). Deterministic input runs locally; only ambiguous input goes to AI, and AI never runs
anything without passing the local safety policy.

![screenshot](docs/screenshot.png) <!-- placeholder: add a screenshot -->

Design: `docs/ARCHITECTURE.md` · build plan: `docs/BUILD-PLAN.md` · decisions: `docs/DECISIONS.md`.

## Install

Needs Python ≥ 3.11 with the venv module (`sudo apt install python3-venv` if missing) and
`xdg-open` (`xdg-utils`). Nothing is installed system-wide; `install.sh` never uses sudo.

```sh
git clone <this repo> ~/code/ai-projects/somaari-ai   # anywhere you like
cd somaari-ai
./install.sh            # --dev also installs pytest/ruff
```

`install.sh` is safe to re-run (e.g. after `git pull`). It:

- creates `.venv/` in the checkout and installs the app into it (editable: config defaults,
  prompts and the icon are read from the checkout, so keep the folder where it is);
- creates `~/.config/somaari-ai/` and `~/.local/share/somaari-ai/` (logs, history);
- writes `~/.config/somaari-ai/config.yaml` with every option commented out — only if absent;
- creates `.env` from `.env.example` with mode 600 — only if absent;
- reports missing optional tools (xfce4-terminal, thunar, browsers, code, ollama) and which API
  keys are empty (names only);
- writes the menu entry `~/.local/share/applications/somaari-ai.desktop` (System / Utility)
  pointing at this checkout's `run.sh`.

Run it from the XFCE menu, or `./run.sh` (arguments pass through: `./run.sh --check` prints the
resolved paths; `./run.sh --profile` prints startup and per-command timings, see
docs/PERFORMANCE.md). From SSH: `DISPLAY=:0 ./run.sh`.

API keys go in `.env` in the checkout (or `~/.config/somaari-ai/.env`); all are optional:

| Key | Enables |
|---|---|
| `TYPESAFE_API_KEY` | AI routing of plain English (Jev) |
| `OPENROUTER_API_KEY` | AI commands and answers via OpenRouter's free models (tried first) |
| `ANTHROPIC_API_KEY` | Claude as fallback generator |

Uninstall: `./uninstall.sh` removes the menu entry and asks before deleting config and data
(`--yes` / `--keep-data` to skip the questions). The checkout itself is left alone — delete the
folder to remove the rest.

Development: `QT_QPA_PLATFORM=offscreen .venv/bin/pytest` and
`.venv/bin/ruff check . && .venv/bin/ruff format .` (after `./install.sh --dev`).

## Using it

- Type shell commands, paths, URLs, `search …` or plain English. AI decisions show as a grey
  `[AI] intent: … · 93%` block (one line with `ui.show_decisions: false`).
- When the app isn't sure, it lists options (web search, open file…, launch app, ask AI, run as
  shell command, …): click one or press its number on an empty line.
- **Tab** completes file names and commands. **Settings** (bottom right) edits display, AI,
  privacy and app options; they are saved to `~/.config/somaari-ai/config.yaml` (only values that
  differ from the defaults; API keys are never shown there — they stay in `.env`).
- The status bar shows Jev, the generator that answered last, Ollama (only checked when enabled)
  and the current folder. Nothing pings cloud services to fill it.

## Privacy: what goes to AI services

Summary: TypeSafe (Jev) sees the text you type when the app can't place it, plus small context;
OpenRouter's **free models may log prompts** (you don't pick the provider — `openrouter/free`
routes each request to a random free model); Anthropic is only called when OpenRouter fails.
`privacy.allow_cloud: false` stops all of it. Ollama is an optional fully local generator.
Details:

Everything deterministic (shell commands, paths, URLs, `search …`, app names) is handled locally
and never sent anywhere. Only input the detector can't place goes to TypeSafe (Jev), and only if
`TYPESAFE_API_KEY` is set and `privacy.allow_cloud` is true.

- **Every Jev request:** your typed text, the OS and desktop name, the *name* of the current
  folder (not its path), and the names of installed app aliases.
- **`open …` requests** (Stage 7) also send a list of real candidates Jev can pick from:
  files/folders in the current folder, the newest items in `~/Downloads`, `~/Documents`,
  `~/Desktop`, your bookmarked folders, or installed applications. Each is described as, e.g.,
  `report.pdf — PDF, 1.2 MB, modified yesterday, in Downloads`, under an opaque id (`c07`). Jev
  only answers with an id; the app opens the path it holds for that id.
- **Plain-English commands and questions** (Stage 8) go to the command generator: OpenRouter's
  free models (`openrouter/free`, needs `OPENROUTER_API_KEY`) first, then Claude
  (`ANTHROPIC_API_KEY`) if that fails. Sent: your request (secrets masked), the OS name, the shell
  and the current folder's name. Free OpenRouter providers may log prompts. For "summarise that",
  also the last ~2000 characters of the previous command's output, secrets masked
  (`privacy.output_chars`, 0 = never). Never environment variables, `.env` or full output.
  Proposed commands are always checked by the local safety policy before anything runs.
- **Recent turns** (Stage 9): Jev and the generator also get short summaries of your last 5
  requests in this window — the request (secrets masked), how it was handled, the command that
  ran, its exit code, its first and last few output lines (masked; none if
  `privacy.output_chars: 0`) and the names of files it listed or opened (none if
  `privacy.share_filenames: false`), capped at ~1500 characters (`history.context_turns`,
  `history.context_chars`; 0 = none). This is what makes "open the main one" work after "show
  the python files".
- `privacy.share_filenames: false` — candidates go without their names
  (`PDF, 1.2 MB, modified yesterday, in Downloads`); picking still works, less precisely.
- `privacy.share_paths: true` — send full paths instead of folder names (off by default).
- `privacy.allow_cloud: false` — no AI calls at all (Jev, OpenRouter, Claude). Ollama (local, off by
  default) is only used when `ollama.enabled: true`; it is never started or asked to download models.
- Locally, `~/.local/share/somaari-ai/logs/jev-decisions.jsonl` records each AI decision for
  tuning: your text (with secrets masked), the answer and its numbers, and for `open …` only the
  chosen id, never file names or paths. Turn it off with `jev.log_decisions: false`.
- Also locally (never uploaded), `~/.local/share/somaari-ai/history/` keeps `turns.jsonl` (the
  turn summaries above, secrets masked; `history.persist: false` to stop) and `commands` (Up/Down
  recall, secrets masked; `history.save_commands: false` to stop).

## Security model

Every shell command — typed or AI-generated — goes through `security.validate()` and gets one of
three verdicts: **allow** (runs), **confirm** (a dialog; Cancel is the default and Enter never
approves) or **block** (never runs).

- **Hard blocks** apply to everything: recursive `rm`/`chmod`/`chown` on `/`, `~`, `/etc` and
  friends, `mkfs`, writes to disks or `/boot`, fork bombs, `curl … | sh`. Config can only add.
- **Typed by you:** trusted, except `sudo`/`su` and the `security.user_confirm` list
  (`rm -r`, `apt install`, `systemctl stop`, `git reset --hard`, …), which ask first.
- **From AI:** runs without asking only if every part is on the read-only list
  (`security.ai_readonly`: `ls`, `df`, `git status`, …) and nothing matches the deny list;
  anything else asks. Unparseable or computed commands are blocked. AI output can only raise a
  verdict, never lower it.
- Jev only picks from options the app supplies (intents, real file candidates by opaque id); it
  never writes commands or paths. Commands come from the generator and are always checked.
- `sudo` and full-screen programs (`top`, `vim`, `ssh`, …) open in `xfce4-terminal` instead.
- API keys are never passed to commands you run, and logs/history are redacted.

## Configuration

Defaults: `config/default.yaml` (commented; read it for every option). Your overrides:
`~/.config/somaari-ai/config.yaml` — nested sections merge, lists replace, unknown keys are
rejected. **Settings** in the app edits the common ones (and rewrites the file without comments).
Check a config with `./run.sh --check`.

| Section | What it controls |
|---|---|
| `router` | AI routing on/off, Jev time budget, act/ask confidence thresholds |
| `terminal` | shell, handoff terminal and programs, scrollback, stop timing |
| `browser`, `search` | browser command, search engine and prefixes (`? …`, `search …`) |
| `applications` | names you can `open`/`launch` → commands |
| `candidates` | folders scanned for `open …`, limits, bookmarks |
| `security` | extra blocks, protected paths, confirm list, AI read-only list and deny list |
| `jev` | model, per-attempt timeout, retries, decision log |
| `generator` | provider order, models, timeouts, token limits |
| `ollama` | local generator (off by default), host, model |
| `privacy` | `allow_cloud`, `share_paths`, `share_filenames`, `output_chars` |
| `history` | saving turns/commands, how much context AI sees |
| `logging`, `ui` | log level/rotation; font, theme, decision display, timestamps |

## Troubleshooting

- **Launched from SSH, "no display found":** run `DISPLAY=:0 ./run.sh` (the Pi's desktop session
  must be logged in).
- **Not in the menu:** re-run `./install.sh`; XFCE picks up
  `~/.local/share/applications/somaari-ai.desktop` within a few seconds (or log out and in).
  If you moved the checkout, re-run `./install.sh` from the new place.
- **"AI routing unavailable — type a command, path or URL." / status "Jev offline":** no
  `TYPESAFE_API_KEY`, no network, `privacy.allow_cloud: false` or `router.ai_routing: false`.
  Commands, paths, URLs and `search …` still work.
- **"No AI generator available.":** no `OPENROUTER_API_KEY` or `ANTHROPIC_API_KEY` (or cloud off
  and Ollama disabled/not running). Pick web search or type the command yourself from the
  chooser.
- **Free-tier rate limits:** OpenRouter's free models are rate-limited and sometimes slow (45 s
  timeout). Any OpenRouter error — rate limit, timeout, bad output — falls back to Claude if
  `ANTHROPIC_API_KEY` is set; the `[AI via …]` line and the status bar show which one answered.
- **Ollama:** off by default (`ollama.enabled: false`). When enabled, the app only detects it — it
  never starts the server or pulls models: run `ollama serve` and `ollama pull <model>` yourself,
  and add `ollama` to `generator.providers`. The status bar shows "not running" otherwise.
- **Config errors:** `./run.sh --check` names the bad key.
