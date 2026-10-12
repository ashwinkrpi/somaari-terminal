<div align="center">

<img src="assets/banner.svg" alt="somaari-ai — a smart terminal for the Raspberry Pi 5" width="100%">

<br>

**Type what you'd type in a terminal — or just say what you want.**<br>
Deterministic input runs locally. Only ambiguous input goes to AI, and nothing AI suggests runs
without passing a local safety policy.

<br>

[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/PySide6-6.8.x-41CD52?logo=qt&logoColor=white)](https://doc.qt.io/qtforpython-6/)
[![Raspberry Pi 5](https://img.shields.io/badge/Raspberry%20Pi-5-C51A4A?logo=raspberrypi&logoColor=white)](https://www.raspberrypi.com/products/raspberry-pi-5/)
[![Platform](https://img.shields.io/badge/platform-Linux%20·%20X11%20·%20XFCE-555?logo=linux&logoColor=white)](#-install)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Version](https://img.shields.io/badge/version-1.0.12-61afef)](CHANGELOG.md)

[Features](#-features) ·
[Install](#-install) ·
[Usage](#-usage) ·
[How it works](#-how-it-works) ·
[Privacy](#-privacy) ·
[Security](#-security-model) ·
[Config](#%EF%B8%8F-configuration) ·
[Troubleshooting](#-troubleshooting) ·
[Safety](docs/SAFETY.md) ·
[Website](https://ashwinkrpi.github.io/somaari-ai/)

</div>

<!-- TODO: screenshot -->

> [!WARNING]
> AI-suggested commands come with no warranty. Review every command before you run it.
> **Data leaving the device:** see [docs/SAFETY.md](docs/SAFETY.md#data-leaving-the-device).

---

## ✨ Features

- 🖥️ **A real terminal**: PTY-backed shell with colours, history, Tab completion, Ctrl+C and
  process-group stop. `sudo` asks for its password right in the window (masked, never saved);
  full-screen programs open in `xfce4-terminal`.
- 💬 **Plain English**: _"open the PDF I downloaded yesterday"_, _"how much disk is free?"_,
  _"summarise that"_.
- ⚡ **Local first**: commands, paths, URLs, `search …` and app names are recognised on the
  device, with no network call.
- 🧭 **AI that picks, not invents**: Jev (TypeSafe) only chooses from options the app supplies,
  including real files listed under opaque ids, so it can't invent a path.
- 🛡️ **Safety policy on every command**: allow, confirm or block, based on a real bash parse.
  AI output can only make a verdict stricter.
- 🔁 **Provider fallback**: OpenRouter free models first, then Claude, then an optional local
  Ollama.
- 🔒 **Privacy switches**: send folder names instead of paths, turn off file names, or turn off
  cloud AI entirely. Keys and secrets are redacted from logs and history.
- 🪶 **Light on the Pi**: heavy modules load lazily, idle CPU is about 0 %, nothing polls, and
  there's no Docker, Electron or database.

> [!NOTE]
> Every AI key is optional. Without any keys, somaari-ai is still a fully working terminal with
> smart openers.

## 🚀 Install

**Requirements:** Raspberry Pi OS / Debian (X11 session), Python ≥ 3.11 with `venv`
(`sudo apt install python3-venv` if missing), and `xdg-open` (`xdg-utils`).

```sh
git clone https://github.com/ashwinkrpi/somaari-ai.git
cd somaari-ai
./install.sh            # --dev also installs pytest + ruff
./run.sh                # or: XFCE menu → System → somaari-ai
```

From SSH: `DISPLAY=:0 ./run.sh`

<details>
<summary><b>What <code>install.sh</code> does</b> (safe to re-run, never uses sudo)</summary>

<br>

- Creates `.venv/` in the checkout and installs the app there in editable mode. Config defaults,
  prompts and the icon are read from the checkout, so keep the folder where it is.
- Creates `~/.config/somaari-ai/` and `~/.local/share/somaari-ai/` (logs, history).
- Writes `~/.config/somaari-ai/config.yaml` with every option commented out, only if the file
  doesn't exist yet.
- Creates `.env` from `.env.example` with mode 600, only if it doesn't exist yet.
- Reports missing optional tools (xfce4-terminal, thunar, browsers, code, ollama) and which API
  keys are empty. It shows key names only.
- Writes the menu entry `~/.local/share/applications/somaari-ai.desktop` (System / Utility),
  pointing at this checkout's `run.sh`.

Nothing is installed system-wide.

</details>

### 🔑 API keys (all optional)

Put keys in `.env` in the checkout, or in `~/.config/somaari-ai/.env`:

| Key | Enables |
|---|---|
| `TYPESAFE_API_KEY` | AI routing of plain English (Jev) |
| `OPENROUTER_API_KEY` | AI commands and answers via OpenRouter's free models (tried first) |
| `ANTHROPIC_API_KEY` | Claude as the fallback generator |

### Uninstall

`./uninstall.sh` removes the menu entry and asks before deleting config and data (use `--yes` or
`--keep-data` to skip the questions). It leaves the checkout alone; delete that folder to remove
the rest.

## 🧑‍💻 Usage

| Type… | What happens |
|---|---|
| `ls -la`, `git status` | Runs in the built-in terminal |
| `~/Downloads`, `report.pdf` | Opens with the default app |
| `github.com` | Opens in your browser |
| `search raspberry pi fan curve` | Web search |
| `vs code`, `launch firefox` | Launches the app |
| `how much disk is free?` | AI proposes `df -h /`, which is checked and then run |
| `open the pdf I downloaded yesterday` | AI picks from your real files |
| `what does that error mean?` | Streams an AI answer (never runs anything) |

- AI decisions show as a grey `[AI] intent: … · 93%` block (one line with
  `ui.show_decisions: false`).
- When the app isn't sure, it lists options (web search, open file…, launch app, ask AI, run as
  shell command…). Click one, or press its number on an empty line.
- **Launching apps:** start GUI apps with `open`, `launch` or `start` (e.g. `launch chromium`) and
  the command box is free again straight away. Typed as a plain shell command (`chromium`,
  `python3 myapp.py`), the app runs in the built-in terminal, which stays busy until you close it.
  For a script with no menu entry, use `setsid python3 myapp.py`.
- **Alt+E** puts the last AI proposal into the input so you can edit it.
- **Tab** completes commands and file names.
- The **side panel** (right; **Ctrl+B** or **Panel** toggles it) has two tabs. *History* lists
  recent commands (`history.panel_commands`, default 50). *Favourites* holds the ones you keep.
  Click a command to put it in the input; double-click or Enter runs it, through the same safety
  checks as a typed command. Mark favourites with ★ or right-click, and add, edit, delete or
  reorder them in the Favourites tab.
- **Keyboard only:** everything works without a mouse. The main keys are **Alt+R** run ·
  **Alt+S** stop · **Ctrl+,** settings · **Ctrl+B** panel · **Ctrl+2**/**Ctrl+3** History/Favourites
  · **Ctrl+1** or **Esc** back to the command box · **F6** switch. Every shortcut is listed in
  [docs/KEYBOARD-SHORTCUTS.md](docs/KEYBOARD-SHORTCUTS.md) (`help` shows a short version).
- **Settings** (bottom right) edits display, AI, privacy and app options.
- The status bar shows Jev, the generator that answered last, Ollama (checked only when enabled)
  and the current folder. It never pings cloud services.
- Run options: `./run.sh --check` prints resolved paths and validates your config.
  `./run.sh --profile` prints startup and per-command timings
  (see [docs/PERFORMANCE.md](docs/PERFORMANCE.md)).

## 🧠 How it works

```mermaid
flowchart LR
    A[You type] --> B{Builtin?}
    B -- yes --> B1[cd · export · history …]
    B -- no --> C{Detector:<br/>URL · path · search<br/>app · shell}
    C -- match --> C1[Run / open locally]
    C -- no match --> D[Jev: intent +<br/>destructive risk]
    D -- open_* --> E[Pick from real<br/>candidates]
    D -- shell_request --> F[Generator:<br/>OpenRouter → Claude → Ollama]
    D -- ask_ai --> G[Streamed answer]
    D -- unsure --> H[Chooser]
    F --> S{security.validate}
    C1 -. shell .-> S
    S -- allow --> X[PTY executor]
    S -- confirm --> Y[Dialog]
    S -- block --> Z[Never runs]
```

Full walkthroughs: [docs/WORKFLOW.md](docs/WORKFLOW.md) (component flows) ·
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (design and rules) ·
[docs/KEYBOARD-SHORTCUTS.md](docs/KEYBOARD-SHORTCUTS.md) (every key) ·
[docs/DECISIONS.md](docs/DECISIONS.md).

## 🔒 Privacy

> [!IMPORTANT]
> **TL;DR:** TypeSafe (Jev) sees the text you type when the app can't place it, plus a little
> context. **OpenRouter's free models may log prompts**, because `openrouter/free` sends each
> request to a random free model and you can't choose which. Anthropic is called only when
> OpenRouter fails. `privacy.allow_cloud: false` stops all cloud calls. Ollama is an optional,
> fully local generator.

Everything deterministic (shell commands, paths, URLs, `search …`, app names) is handled locally
and never sent anywhere. Only input the detector can't place goes to Jev, and only when
`TYPESAFE_API_KEY` is set and `privacy.allow_cloud` is true.

<details>
<summary><b>Exactly what is sent, and what stays local</b></summary>

<br>

- **Every Jev request:** your typed text, the OS and desktop name, the _name_ of the current
  folder (not its path), and the names of installed app aliases.
- **`open …` requests** also send a list of real candidates Jev can pick from: files and folders
  in the current folder; the newest items in `~/Downloads`, `~/Documents` and `~/Desktop`; your
  bookmarked folders; or installed applications. Each one is described like
  `report.pdf — PDF, 1.2 MB, modified yesterday, in Downloads` under an opaque id (`c07`). Jev
  answers only with an id, and the app opens the path it holds for that id.
- **Plain-English commands and questions** go to the command generator: OpenRouter's free models
  (`openrouter/free`, needs `OPENROUTER_API_KEY`) first, then Claude (`ANTHROPIC_API_KEY`) if that
  fails.
  - Sent: your request (secrets masked), the OS name, the shell and the current folder's name.
  - For "summarise that": also the last ~2000 characters of the previous command's output,
    secrets masked (`privacy.output_chars`; 0 = never).
  - Never sent: environment variables, `.env` or full output.
  - Proposed commands are always checked by the local safety policy before anything runs.
- **Recent turns:** Jev and the generator also get short summaries of your last 5 requests in
  this window, capped at ~1500 characters (`history.context_turns`, `history.context_chars`;
  0 = none). Each summary holds:
  - the request (secrets masked) and how it was handled;
  - the command that ran and its exit code;
  - its first and last few output lines, masked (none if `privacy.output_chars: 0`);
  - the names of files it listed or opened (none if `privacy.share_filenames: false`).

  This is what makes "open the main one" work after "show the python files".
- `privacy.share_filenames: false`: candidates are sent without their names
  (`PDF, 1.2 MB, modified yesterday, in Downloads`). Picking still works, but less precisely.
- `privacy.share_paths: true`: sends full paths instead of folder names (off by default).
- `privacy.allow_cloud: false`: no AI calls at all (Jev, OpenRouter, Claude). Ollama (local, off
  by default) is used only with `ollama.enabled: true`. The app never starts Ollama or asks it to
  download models.
- **Local only:** `~/.local/share/somaari-ai/logs/jev-decisions.jsonl` records each AI decision
  for tuning: your text (secrets masked), the answer and its numbers. For `open …` it records only
  the chosen id, never file names or paths. Turn it off with `jev.log_decisions: false`.
- **Local only:** `~/.local/share/somaari-ai/history/` keeps two files, neither of them uploaded:
  - `turns.jsonl`: the turn summaries above, secrets masked. `history.persist: false` stops it.
  - `commands`: Up/Down recall, secrets masked. `history.save_commands: false` stops it.

</details>

## 🛡️ Security model

Every shell command, whether you typed it or AI generated it, goes through `security.validate()`
and gets one of three verdicts:

| Verdict | Result |
|---|---|
| ✅ **allow** | Runs |
| ⚠️ **confirm** | A dialog. Cancel is the default and Enter never approves; Alt+R runs once, Alt+C/Esc cancels |
| ⛔ **block** | Never runs, not even with confirmation |

<details>
<summary><b>Rules</b></summary>

<br>

- **Hard blocks** apply to everything: recursive `rm`/`chmod`/`chown` on `/`, `~`, `/etc` and
  similar paths, `mkfs`, writes to disks or `/boot`, fork bombs, `curl … | sh`. Config can only
  add to this list.
- **Typed by you:** trusted, except `sudo`/`su` and the `security.user_confirm` list (`rm -r`,
  `apt install`, `systemctl stop`, `git reset --hard`, …), which ask first.
- **From AI:** runs without asking only if every part is on the read-only list
  (`security.ai_readonly`: `ls`, `df`, `git status`, …) and nothing matches the deny list.
  Anything else asks first. Commands that can't be parsed, or whose command name is computed at
  run time, are blocked. AI output can only make a verdict stricter, never looser.
- Jev only picks from options the app supplies: intents, and real file candidates by opaque id.
  It never writes commands or paths. Commands come from the generator and are always checked.
- `sudo` runs in the window after confirmation; full-screen programs (`top`, `vim`, `ssh`,
  `sudo nano`, …) and root shells (`sudo -i`, `su`) open in `xfce4-terminal` instead.
- API keys are never passed to commands you run, and logs and history are redacted.

</details>

## ⚙️ Configuration

The defaults are in [`config/default.yaml`](config/default.yaml), which is commented and lists
every option. Put your overrides in `~/.config/somaari-ai/config.yaml`:

- Nested sections merge, lists replace, and unknown keys are rejected.
- **Settings** in the app edits the common options. Saving rewrites the file without comments.
- `./run.sh --check` validates your config.

<details>
<summary><b>Config sections</b></summary>

<br>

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

</details>

## 🩺 Troubleshooting

<details>
<summary><b>"no display found" when launched from SSH</b></summary>

Run `DISPLAY=:0 ./run.sh`. The Pi's desktop session must be logged in.
</details>

<details>
<summary><b>An app I started keeps the command "running"</b></summary>

Some apps (`chromium`, Python GUI scripts) stay in the foreground when typed as shell commands, so
Stop stays enabled until you close them. Others (`code`) hand off to a background process and
return at once. Use `launch chromium` (or `open …` / `start …`) to start it detached, or
`setsid <command>` for scripts. Avoid `chromium &`: the app is closed when the command finishes.
</details>

<details>
<summary><b>Not in the menu</b></summary>

Re-run `./install.sh`. XFCE picks up `~/.local/share/applications/somaari-ai.desktop` within a
few seconds (or log out and back in). If you moved the checkout, re-run `./install.sh` from the
new location.
</details>

<details>
<summary><b>"AI routing unavailable — type a command, path or URL." / status "Jev offline"</b></summary>

This means one of: no `TYPESAFE_API_KEY`, no network, `privacy.allow_cloud: false`, or
`router.ai_routing: false`. Commands, paths, URLs and `search …` still work.
</details>

<details>
<summary><b>"No AI generator available."</b></summary>

This means there's no `OPENROUTER_API_KEY` or `ANTHROPIC_API_KEY`, or cloud AI is off and Ollama
is disabled or not running. Pick web search from the chooser, or type the command yourself.
</details>

<details>
<summary><b>Free-tier rate limits / slow answers</b></summary>

OpenRouter's free models are rate-limited and sometimes slow (45 s timeout). Any OpenRouter error
(rate limit, timeout, bad output) falls back to Claude if `ANTHROPIC_API_KEY` is set. The
`[AI via …]` line and the status bar show which one answered.
</details>

<details>
<summary><b>Ollama</b></summary>

Ollama is off by default (`ollama.enabled: false`). When it's enabled, the app only detects it; it
never starts the server or pulls models. Run `ollama serve` and `ollama pull <model>` yourself,
and add `ollama` to `generator.providers`. Otherwise the status bar shows "not running".
</details>

<details>
<summary><b>Config errors</b></summary>

`./run.sh --check` names the bad key.
</details>

## 🛠️ Development

```sh
./install.sh --dev
QT_QPA_PLATFORM=offscreen .venv/bin/pytest          # tests (offscreen, no live AI calls)
.venv/bin/ruff check . && .venv/bin/ruff format .   # lint + format
scripts/ship.py                                      # push: patch bump (0.1.0 -> 0.1.1), commit, push
scripts/ship.py major                                # bigger bump: minor, major (1.0.0) or X.Y.Z
```

Built with Python, PySide6, pydantic v2, tree-sitter-bash, the TypeSafe SDK, httpx and the
Anthropic SDK. The reason for each dependency is in [docs/DECISIONS.md](docs/DECISIONS.md), and
changes are listed in [CHANGELOG.md](CHANGELOG.md). See [CONTRIBUTING.md](CONTRIBUTING.md) for
pull requests and [SECURITY.md](SECURITY.md) to report a vulnerability.

## License

MIT, see [LICENSE](LICENSE). The software comes with no warranty; review AI-suggested
commands before running them.

<div align="center">
<br>
<sub>Made for a Raspberry Pi 5 on the desk.</sub>
</div>
