<div align="center">

<img src="../assets/banner.svg" alt="somaari-terminal — a smart terminal for the Raspberry Pi 5" width="100%">

<br>

**The somaari-terminal guide: install it, add your keys, find your way around the window.**<br>
For how it works inside, privacy, the security model and development, see the [README](../README.md).

<br>

[Installation](#-installation) ·
[Configuration](#%EF%B8%8F-configuration) ·
[Using the app](#-using-the-app) ·
[Troubleshooting](#-troubleshooting) ·
[Keyboard shortcuts](KEYBOARD-SHORTCUTS.md) ·
[README](../README.md)

</div>

<img src="images/overview.png" alt="The main window: command output on the left, History in the side panel, status bar at the bottom" width="100%">

> [!NOTE]
> Screenshots are made by [`scripts/screenshots.py`](../scripts/screenshots.py) from sample files
> and canned AI answers, not a real machine or real AI calls.

> [!WARNING]
> AI-suggested commands come with no warranty. Review every command before you run it.

<details>
<summary><b>Contents</b></summary>

<br>

- 🚀 [Installation](#-installation): [Requirements](#requirements) · [Install](#install) ·
  [What install.sh does](#what-installsh-does) · [Updating](#updating) ·
  [Uninstall](#uninstall)
- ⚙️ [Configuration](#%EF%B8%8F-configuration): [API keys](#api-keys) ·
  [Config file](#config-file) · [Config sections](#config-sections) ·
  [Settings window](#settings-window)
- 🧭 [Using the app](#-using-the-app): [The window](#the-window) ·
  [What you can type](#what-you-can-type) · [When the app isn't sure](#when-the-app-isnt-sure) ·
  [AI commands and answers](#ai-commands-and-answers) ·
  [Confirm and block](#confirm-and-block) · [Launching apps](#launching-apps) ·
  [sudo and full-screen programs](#sudo-and-full-screen-programs) ·
  [Builtins](#builtins) · [History and Favourites](#history-and-favourites) ·
  [Keyboard](#keyboard) · [Status bar](#status-bar) · [Run options](#run-options)
- 🩺 [Troubleshooting](#-troubleshooting)

</details>

---

## 🚀 Installation

### Requirements

| You need | Why |
|---|---|
| 🍓 A **Raspberry Pi 5** (or any Debian-based Linux) with an **X11** desktop | The app is built and tested on Raspberry Pi OS / Twister OS with XFCE |
| 🐍 **Python 3.11+** with `venv` | Runs the app. `sudo apt install python3-venv` if it's missing |
| 🔗 `xdg-open` (`xdg-utils`) | Opens files and URLs with your default apps |
| 🖥️ `xfce4-terminal` (optional) | Full-screen programs (`top`, `vim`, `ssh`, …) open in it |
| 🔑 API keys (optional) | Only for the AI features; see [API keys](#api-keys) |

### Install

```sh
git clone https://github.com/ashwinkrpi/somaari-terminal.git
cd somaari-terminal
./install.sh            # --dev also installs pytest + ruff; --slim saves ~160 MB of disk
somaari-terminal        # or ./run.sh, or XFCE menu → System → somaari-terminal
```

`somaari-terminal` works from any folder once `~/.local/bin` is on your PATH. Debian's
`~/.profile` adds it at login when the folder exists, so after the very first install you may
need to log out and back in; until then, `./run.sh` in the checkout does the same.

From SSH: `somaari-terminal` gives a prompt in your terminal
([command-line mode](#command-line-mode-ssh-no-display)); `somaari-terminal --cli` forces that
mode when a display is set. `DISPLAY=:0 somaari-terminal` opens the window on the Pi's desktop
(its session must be logged in).

### What install.sh does

It's safe to re-run and never uses sudo. Nothing is installed system-wide.

- Creates `.venv/` in the checkout and installs the app there in editable mode. Config defaults,
  prompts and the icon are read from the checkout, so keep the folder where it is.
- Creates `~/.config/somaari-terminal/` and `~/.local/share/somaari-terminal/` (logs, history).
- Writes `~/.config/somaari-terminal/config.yaml` with every option commented out, only if the file
  doesn't exist yet.
- Creates `.env` from `.env.example` with mode 600, only if it doesn't exist yet.
- Reports missing optional tools (xfce4-terminal, thunar, browsers, code, ollama) and which API
  keys are empty. It shows key names only.
- Writes the menu entry `~/.local/share/applications/somaari-terminal.desktop` (System / Utility),
  pointing at this checkout's `run.sh`.
- Links `~/.local/bin/somaari-terminal` to this checkout's `run.sh`, so `somaari-terminal` and
  `somaari-terminal --cli` work without activating the venv. A file already there that isn't
  such a link is left alone (and reported); a link from an older checkout is updated.
- With `--slim`: deletes the ~160 MB of PySide6 the app never loads (Qt Designer, Linguist, QML
  and Quick, headers, translations), bringing `.venv` from ~356 MB to ~196 MB. It checks that Qt
  still starts first and puts everything back if not. It's remembered: later `./install.sh`
  runs remove the files again after pip. To undo, delete `.venv/.somaari-slim` and run
  `.venv/bin/pip install --force-reinstall --no-deps PySide6-Essentials`.

### Updating

```sh
git pull
./install.sh
```

Your `.env`, `config.yaml`, history and favourites are kept.

### Uninstall

`./uninstall.sh` removes the menu entry and the `~/.local/bin/somaari-terminal` link, then asks
before deleting config and data. `--yes` deletes them without asking; `--keep-data` removes only
the menu entry and the link. It leaves the checkout alone;
delete that folder to remove the rest.

---

## ⚙️ Configuration

### API keys

Every key is optional. Without any keys, somaari-terminal is still a fully working terminal with smart
openers. Put keys in `.env` in the checkout, or in `~/.config/somaari-terminal/.env`:

| Key | Enables |
|---|---|
| `TYPESAFE_API_KEY` | AI routing of plain English (Jev) |
| `OPENROUTER_API_KEY` | AI commands and answers via OpenRouter's free models (tried first) |
| `ANTHROPIC_API_KEY` | Claude as the fallback generator |

Restart the app after changing `.env`. Keys are never passed to commands you run, never logged,
and masked in history. What each service gets to see: [README → Privacy](../README.md#-privacy).

### Config file

The defaults are in [`config/default.yaml`](../config/default.yaml), which is commented and lists
every option. Put your overrides in `~/.config/somaari-terminal/config.yaml`:

- Nested sections merge, lists replace, and unknown keys are rejected.
- The [Settings window](#settings-window) edits the common options. Saving rewrites the file
  without comments.
- `somaari-terminal --check` validates your config and names any bad key.
- In command-line mode, `config set KEY VALUE` and `config edit` change it with the same checks.

### Config sections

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

### Settings window

<img src="images/settings.png" alt="Settings window, AI tab: Jev on, thresholds, generator providers in order, models, Ollama" width="365">

**Settings** (bottom right, or **Ctrl+,**) has four tabs:

| Tab | Options |
|---|---|
| **Display** | Full `[AI]` decision block or one line · timestamp each command · how many commands the History panel shows |
| **AI** | Use Jev on/off · custom act/ask confidence thresholds · generator providers (order, which are used, models) · Ollama on/off and its URL |
| **Privacy** | Allow cloud AI · send full paths · send file names of `open …` candidates · how much output "summarise that" sends |
| **Apps** | Search engine · browser command · terminal for full-screen programs |

---

## 🧭 Using the app

### The window

- **Command box** (bottom): type a command or a request, then press **Enter** or **Run**.
  **Stop** ends the running command.
- **Output** (middle): command output in colour, AI decisions and answers.
- **Side panel** (right): **History** and **Favourites**. **Ctrl+B** or the **Panel** button
  shows or hides it.
- **Status bar** (bottom): see [Status bar](#status-bar).

### What you can type

| Type… | What happens |
|---|---|
| `ls -la`, `git status` | Runs in the built-in terminal |
| `~/Downloads`, `report.pdf` | Opens with the default app |
| `github.com` | Opens in your browser |
| `search raspberry pi fan curve`, `? gpio pins` | Web search |
| `vs code`, `launch firefox` | Launches the app |
| `how much disk is free?` | AI proposes `df -h /`, which is checked and then run |
| `open the pdf I downloaded yesterday` | AI picks from your real files |
| `what does that error mean?`, `summarise that` | Streams an AI answer (never runs anything) |

<img src="images/open-file.png" alt="open the pdf I downloaded yesterday: Jev picks pi5-datasheet.pdf in Downloads and it opens" width="100%">

Commands, paths, URLs, `search …` and app names are recognised on the device, with no network
call. Only input the app can't place goes to AI. **Tab** completes commands and file names.

### When the app isn't sure

<img src="images/chooser.png" alt="pi fan: not sure, so a numbered list of options: web search, have AI write the command, open file, ask AI, run as shell command, cancel" width="100%">

It lists options (web search, open file…, launch app, ask AI, run as shell command…). Click one,
or press its number on an empty line.

### AI commands and answers

<img src="images/ai-command.png" alt="show me the python files here: AI proposes find . -name '*.py', which is read-only, so it runs" width="100%">

- AI decisions show as a grey `[AI] intent: … · 93%` block (one line with
  `ui.show_decisions: false`, or untick it in Settings → Display).
- A proposed command shows which provider made it (`[AI via …]`) and always goes through the
  safety checks before it runs.
- **Alt+E** puts the last AI proposal into the command box so you can edit it.
- The app remembers your last few requests in this window, so follow-ups work: _"show the python
  files"_, then _"open the main one"_.
- A question gets a streamed answer instead, and nothing runs:

<img src="images/ask-ai.png" alt="what does exit code 137 mean?: a streamed AI answer about SIGKILL and the out-of-memory killer" width="100%">

### Confirm and block

<img src="images/confirm.png" alt="Run this command? dialog for docker image prune -a, proposed by AI, with the reasons and Run once / Cancel" width="100%">

Every command, typed or from AI, gets a verdict: **allow** runs it, **confirm** asks first,
**block** never runs it. In the **Run this command?** dialog, Cancel is the default and **Enter**
never approves: **Alt+R** runs once, **Alt+C** or **Esc** cancels. What gets which verdict:
[README → Security model](../README.md#%EF%B8%8F-security-model).

### Launching apps

Start GUI apps with `open`, `launch` or `start` (e.g. `launch chromium`); the command box is free
again straight away. Typed as a plain shell command (`chromium`, `python3 myapp.py`), the app runs
in the built-in terminal, which stays busy until you close it. For a script with no menu entry,
use `setsid python3 myapp.py`. Add your own names under `applications:` in the config.

### sudo and full-screen programs

- `sudo` asks for its password right in the window, after confirmation. The password is masked
  and never saved.
- While a command runs, **Enter** sends what you type to it (for `read`, prompts, …).
- Full-screen programs (`top`, `htop`, `vim`, `less`, `ssh`, `sudo nano`, …) and root shells
  (`sudo -i`, `su`) open in `xfce4-terminal` instead.

### Builtins

These run inside the app because they change its state. Type `help` for the full list.

| Builtin | Does |
|---|---|
| `cd [dir\|-\|~]` | Change folder (no argument = home, `-` = previous) |
| `pwd` | Print the current folder |
| `export [NAME=val]`, `unset NAME` | Set or remove session environment variables |
| `history [N]` | Show the last N commands |
| `clear` | Clear the output (also **Ctrl+L**) |
| `exit` | Close the app (also **Ctrl+D** on an empty line) |
| `help` | Short help with the main keys (also **F1**) |
| `about [copy]` | Version, developer and debug info (also the **About** button, bottom right, or **Alt+A**); `about copy` puts the debug info on the clipboard for bug reports |

Lines with pipes, `&&` or redirection (`cd x && ls`) go to bash instead.

### History and Favourites

<img src="images/favourites.png" alt="Favourites tab: named favourites with their commands, and Add, Edit, Delete, up and down buttons" width="280">

- **History** lists recent commands (`history.panel_commands`, default 50).
- **Favourites** holds the ones you keep. Mark one with ★ or right-click, and add, edit, delete
  or reorder them in the Favourites tab.
- Click a command to put it in the command box; double-click or **Enter** runs it, through the
  same safety checks as a typed command.
- **Up**/**Down** in the command box recall earlier commands.

### Keyboard

Everything works without a mouse. The main keys are **Alt+R** run · **Alt+S** stop ·
**Ctrl+,** settings · **Alt+A** about · **F1** help · **Ctrl+B** panel · **Ctrl+2**/**Ctrl+3** History/Favourites ·
**Ctrl+1** or **Esc** back to the command box · **F6** switch. Every key, by area, with a
keyboard-only walkthrough: [KEYBOARD-SHORTCUTS.md](KEYBOARD-SHORTCUTS.md).

### Status bar

Shows Jev, the generator that answered last, Ollama (checked only when enabled) and the current
folder. It never pings cloud services.

### Command-line mode (SSH, no display)

Run `somaari-terminal` in an SSH session with no display and you get a prompt in your own
terminal instead of the window, with a one-line note saying so. `somaari-terminal --cli` starts
it anywhere, even when a display is set (for example in a terminal on the Pi's desktop, or over
`ssh -X`). From the checkout, `./run.sh` and `./run.sh --cli` do the same.

```text
$ ssh pi
$ somaari-terminal
no display here — running in command-line mode (`help` lists what works)
somaari-terminal 1.1.3 — type a shell command, `help` or `about`. Ctrl+D or `exit` leaves.
somaari ~ $ how much disk is free?
```

The same routing, AI and safety checks apply. What differs from the window:

| In the window | In command-line mode |
|---|---|
| Confirmation dialog | The same reasons, then `Run this? [y/N]`. Only `y` or `yes` runs it; anything else cancels and puts the command back on the line to edit. A blocked command never asks. |
| Clickable choices | A numbered list, then `Choose 1–N (Enter = cancel):` |
| Full-screen programs open in a terminal window | They run right there, on your terminal (`vim`, `htop`, `sudo -i`, …) |
| Opens URLs, files and apps | With no display it prints the URL or path instead, and refuses to launch apps |
| Copy to clipboard (`about copy`) | Sent to your own terminal's clipboard (OSC 52); some terminals ignore it |
| Stop button | **Ctrl+C** stops the running command or cancels the AI wait; at the prompt it clears the line |

Up/Down and **Ctrl+R** go through your shell's history, **Tab** completes commands and paths,
and **Ctrl+D** on an empty line (or `exit`) leaves. While a command runs, what you type goes to
it, so `sudo` asks for its password there. It is light: no window toolkit is loaded, nothing
runs while the prompt waits, and it starts in about 0.3 s on a Pi 5.

The side panel, Settings window and status bar become commands. They print plain lines, and
none of them runs anything by itself:

| Command | Does |
|---|---|
| `history [N]` | Lists your history (last N). `!N` puts entry N on the line to edit or send |
| `fav` | Lists your favourites, numbered |
| `fav add [--name NAME] [COMMAND]` | Keeps a command; with no command, the last one you ran |
| `fav run N` or `fav run NAME` | Puts that favourite on the line, to edit or send |
| `fav rm N` · `fav mv N up\|down` · `fav rename N NAME` | Removes (asks first), moves or names one |
| `config` | Shows the settings the Settings window has, with their values |
| `config get KEY` · `config set KEY VALUE` | Reads or changes one, e.g. `config set ui.timestamps true`. A bad value is refused and nothing is written |
| `config edit` | Opens your config file in `$VISUAL` / `$EDITOR` (else nano, vi). If the edit is not valid, the old file is kept |
| `status` | Jev, the AI generator, Ollama (checked only if enabled) and the current folder |
| `help` | What works in command-line mode |

Favourites and history are the same files the window uses, so a favourite added over SSH is in
the window's panel the next time it starts, and the other way round. `settings`, `panel` and
`theme` exist only in the window; typed here, they say so.

`DISPLAY=:0 somaari-terminal` still opens the window on the Pi's own screen.

### Run options

`./run.sh` in the checkout takes the same options as `somaari-terminal`.

| Command | Does |
|---|---|
| `somaari-terminal` | The window, or command-line mode when there is no display |
| `somaari-terminal --cli` | Command-line mode in this terminal, even when a display is set |
| `somaari-terminal --check` | Prints resolved paths and validates your config |
| `somaari-terminal --version` | Prints the version |
| `somaari-terminal --about` | Prints version, developer and debug info (`--about --copy` copies the debug info with wl-copy/xclip, through your terminal over SSH, or prints it if none works) |
| `somaari-terminal --profile` | Prints startup and per-command timings (see [PERFORMANCE.md](PERFORMANCE.md)) |

---

## 🩺 Troubleshooting

**Starting the app**

<details>
<summary><b>Using it over SSH</b></summary>

With no display, `somaari-terminal` starts [command-line mode](#command-line-mode-ssh-no-display)
in your SSH terminal. To open the window on the Pi's own screen instead, run
`DISPLAY=:0 somaari-terminal` (the Pi's desktop session must be logged in). With `ssh -X` a
display is set, so the window is tried over X forwarding: use `somaari-terminal --cli` for the
prompt.
</details>

<details>
<summary><b><code>somaari-terminal: command not found</code></b></summary>

`install.sh` puts the command in `~/.local/bin`. If that folder didn't exist when you logged in,
it isn't on your PATH yet: log out and back in, or add `export PATH="$HOME/.local/bin:$PATH"` to
your shell's rc file. `./run.sh` in the checkout always works. If `install.sh` said it left
`~/.local/bin/somaari-terminal` alone, something else already uses that name.
</details>

<details>
<summary><b>Not in the menu</b></summary>

Re-run `./install.sh`. XFCE picks up `~/.local/share/applications/somaari-terminal.desktop` within a
few seconds (or log out and back in). If you moved the checkout, re-run `./install.sh` from the
new location.
</details>

<details>
<summary><b>Config errors</b></summary>

`somaari-terminal --check` names the bad key.
</details>

**Running commands**

<details>
<summary><b>An app I started keeps the command "running"</b></summary>

Some apps (`chromium`, Python GUI scripts) stay in the foreground when typed as shell commands, so
Stop stays enabled until you close them. Others (`code`) hand off to a background process and
return at once. Use `launch chromium` (or `open …` / `start …`) to start it detached, or
`setsid <command>` for scripts. Avoid `chromium &`: the app is closed when the command finishes.
</details>

**AI**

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

<div align="center">
<br>
<sub>Back to the <a href="../README.md">README</a>.</sub>
</div>
