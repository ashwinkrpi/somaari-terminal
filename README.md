<div align="center">

<img src="assets/banner.svg" alt="somaari-terminal — a smart terminal for the Raspberry Pi 5" width="100%">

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
[![Version](https://img.shields.io/badge/version-1.1.1-61afef)](CHANGELOG.md)

[Features](#-features) ·
[Install](#-install) ·
[Usage](#-usage) ·
[How it works](#-how-it-works) ·
[Privacy](#-privacy) ·
[Security](#-security-model) ·
[Guide](docs/GUIDE.md) ·
[Safety](docs/SAFETY.md) ·
[Website](https://ashwinkrpi.github.io/somaari-terminal/)

</div>

<img src="docs/images/overview.png" alt="somaari-terminal: command output, History side panel and status bar" width="100%">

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
- 📡 **Over SSH too**: with no display, `somaari-terminal` (or `somaari-terminal --cli`) gives
  the same routing, AI and safety checks as a prompt in your own terminal, without loading Qt.
- 🪶 **Light on the Pi**: heavy modules load lazily, idle CPU is about 0 %, nothing polls, and
  there's no Docker, Electron or database.

> [!NOTE]
> Every AI key is optional. Without any keys, somaari-terminal is still a fully working terminal with
> smart openers.

## 🚀 Install

You need a Raspberry Pi 5 (or any Debian-based Linux) with an X11 desktop, Python ≥ 3.11 with
`venv`, and `xdg-open`:

```sh
git clone https://github.com/ashwinkrpi/somaari-terminal.git
cd somaari-terminal
./install.sh            # --dev also installs pytest + ruff; --slim saves ~160 MB of disk
somaari-terminal        # or ./run.sh, or XFCE menu → System → somaari-terminal
somaari-terminal --cli  # command-line mode in this terminal (the default over SSH)
```

`install.sh` links `~/.local/bin/somaari-terminal` to the checkout's `run.sh`. If the command
isn't found right after the first install, log out and back in (or use `./run.sh`).

The [guide](docs/GUIDE.md) covers the rest:
- [Requirements](docs/GUIDE.md#requirements) and
  [what install.sh does](docs/GUIDE.md#what-installsh-does) (safe to re-run, never uses sudo)
- [API keys](docs/GUIDE.md#api-keys): `TYPESAFE_API_KEY`, `OPENROUTER_API_KEY`,
  `ANTHROPIC_API_KEY`, all optional
- [Config file](docs/GUIDE.md#config-file), [config sections](docs/GUIDE.md#config-sections) and
  the [Settings window](docs/GUIDE.md#settings-window)
- [Updating](docs/GUIDE.md#updating) and [uninstalling](docs/GUIDE.md#uninstall)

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

Over SSH with no display, `somaari-terminal` gives you a prompt in your own terminal instead of
the window; `somaari-terminal --cli` does the same when a display is set. History, Favourites,
Settings and the status bar become the `history`, `!N`, `fav`, `config` and `status` commands:
[Command-line mode](docs/GUIDE.md#command-line-mode-ssh-no-display).

Everything else, from launching apps and `sudo` to History, Favourites and the Settings window:
[Using the app](docs/GUIDE.md#-using-the-app). Every key:
[docs/KEYBOARD-SHORTCUTS.md](docs/KEYBOARD-SHORTCUTS.md). Something not working:
[Troubleshooting](docs/GUIDE.md#-troubleshooting).

## 🧠 How it works

<img src="assets/architecture.svg" alt="A typed line is checked for a builtin, then by the detector, which runs or opens matches locally. Anything else goes to Jev: open picks from real candidates, ask_ai streams an answer, unsure shows a chooser, and shell_request goes to the generator. Generated and local shell commands pass security.validate: allow runs in the PTY executor, confirm shows a dialog, block never runs." width="640">

Full walkthroughs: [docs/WORKFLOW.md](docs/WORKFLOW.md) (component flows) ·
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (design and rules) ·
[docs/GUIDE.md](docs/GUIDE.md) (using the app) ·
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
- **Local only:** `~/.local/share/somaari-terminal/logs/jev-decisions.jsonl` records each AI decision
  for tuning: your text (secrets masked), the answer and its numbers. For `open …` it records only
  the chosen id, never file names or paths. Turn it off with `jev.log_decisions: false`.
- **Local only:** `~/.local/share/somaari-terminal/history/turns.jsonl` keeps the turn summaries
  above, secrets masked. `history.persist: false` stops it.
- **Local only:** Up/Down recall and the History panel show your shell's own history file
  (`~/.zsh_history`, `~/.bash_history`, fish, tcsh; ksh/mksh read-only). Commands run in
  somaari-terminal are appended to it with secrets masked; start a line with a space to keep it out.
  `history.save_commands: false` stops the writing; `history.shell_history_file` picks the file.
- **Never sent:** a line that looks like it holds a secret (API key, token, password, webhook
  URL) is not sent to Jev or the generator; you can run it as typed, edit it or cancel.

</details>

## 🛡️ Security model

Every shell command, whether you typed it or AI generated it, goes through `security.validate()`
and gets one of three verdicts:

| Verdict | Result |
|---|---|
| ✅ **allow** | Runs |
| ⚠️ **confirm** | A dialog asks first; Cancel is the default and Enter never approves ([keys](docs/GUIDE.md#confirm-and-block)) |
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
  `sudo nano`, …) and root shells (`sudo -i`, `su`) open in `xfce4-terminal` instead. In
  command-line mode they run on your own terminal, and confirmation is a `Run this? [y/N]` prompt.
- API keys are never passed to commands you run, and logs and history are redacted.

</details>

## 🛠️ Development

```sh
./install.sh --dev
QT_QPA_PLATFORM=offscreen .venv/bin/pytest          # tests (offscreen, no live AI calls)
.venv/bin/ruff check . && .venv/bin/ruff format .   # lint + format
scripts/ship.py                                      # push: patch bump (0.1.0 -> 0.1.1), commit, push
scripts/ship.py major                                # bigger bump: minor, major (1.0.0) or X.Y.Z
```

Built with Python, PySide6, pydantic v2, tree-sitter-bash, the TypeSafe SDK and httpx2 (OpenRouter,
Claude and Ollama are called over plain HTTP; there is no Anthropic SDK). The reason for each dependency is in [docs/DECISIONS.md](docs/DECISIONS.md), and
changes are listed in [CHANGELOG.md](CHANGELOG.md). See [CONTRIBUTING.md](CONTRIBUTING.md) for
pull requests and [SECURITY.md](SECURITY.md) to report a vulnerability.

## License

MIT, see [LICENSE](LICENSE). The software comes with no warranty; review AI-suggested
commands before running them.

<div align="center">
<br>
<sub>Made for a Raspberry Pi 5 on the desk.</sub>
</div>
