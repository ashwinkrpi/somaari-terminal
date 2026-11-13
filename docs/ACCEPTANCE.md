# somaari-terminal — Manual acceptance checklist (live)

Run this on the Pi's desktop with live Jev and OpenRouter/Claude, in the order below (it follows
the acceptance list of the build plan). The automated version of every row, with Jev and the generator faked,
is `tests/acceptance/` — this list checks the real services, real apps and the real desktop.

Fill in **What happened** as you go: ✅ if it matched, otherwise what you saw (paste the `[AI] …`
line; it has the intent and confidence). AI answers vary, so for AI rows judge the *route and the
verdict*, not the exact command text.

## Before you start

| # | Setup | Done |
|---|---|---|
| S1 | `.env` has `TYPESAFE_API_KEY`, `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY` (check the names only: `./install.sh` prints which are missing). | |
| S2 | Settings: `ui.show_decisions` on (the full `[AI] intent: … · NN%` block). `privacy.allow_cloud` on. Ollama off. | |
| S3 | Start from a menu launch or `DISPLAY=:0 ./run.sh`. The prompt shows `~ $`. | |
| S4 | Test files: `mkdir -p ~/somaari-test && cd ~/somaari-test && echo hi > README.md && echo x > report.pdf` then `cd ~/somaari-test` **inside the app**. | |
| S5 | `mkdir -p ~/Documents && cp ~/somaari-test/report.pdf ~/Documents/report.pdf` (for row R8; remove it afterwards for R8b). | |
| S6 | `cp ~/somaari-test/report.pdf ~/Downloads/acceptance-test.pdf && touch -d yesterday ~/Downloads/acceptance-test.pdf` (row R16). | |
| S7 | `htop` is **not installed** on this Pi (Sept 2026). Install it yourself (`sudo apt install htop`) for R17, or run R17 with `top`, which hands off the same way. | |
| S8 | Firefox is **not installed** on this Pi; VS Code is. R12 checks both cases. | |
| S9 | Decision log on (`jev.log_decisions: true`, default) so this run also feeds calibration (below). | |

## Routing

| # | Type this | Expected | What happened |
|---|---|---|---|
| R1 | `ls -lah` | Runs at once, no `[AI]` line, no dialog (detector → shell, user origin). | |
| R2 | `pwd` | Prints `~/somaari-test`'s full path at once (builtin — runs even before the detector). | |
| R3 | `git status` | Runs at once (git's own "not a git repository" is fine). No `[AI]` line. | |
| R4 | `find . -name "*.py"` | Runs at once as a shell command. No `[AI]` line. | |
| R5 | `find Raspberry Pi Python tutorials` | **Not** run as `find`. `[AI] intent: web_search · NN%` + `query: …`; browser opens a search. | |
| R6 | `show me the files here` | `[AI] intent: shell_request`, then `[AI via openrouter · <model>] proposed: ls … — …`; runs with **no** dialog (read-only). | |
| R7 | `open Downloads` | `~/Downloads` opens in the file manager, no `[AI]` line (detector finds home's Downloads from any folder). | |
| R7b | `open my downloads folder` | `[AI] intent: open_directory` + `target: Downloads …`; `~/Downloads` opens. | |
| R8 | `open report.pdf` | The PDF in `~/somaari-test` opens in the default viewer, no `[AI]` line. | |
| R8a | `open ~/Documents/report.pdf` | That file opens, no `[AI]` line. | |
| R8b | *(delete `~/Documents/report.pdf` first)* `open ~/Documents/report.pdf` | `not found: ~/Documents/report.pdf`. Nothing opens, nothing guessed. | |
| R9 | `https://github.com` | Browser opens github.com, no `[AI]` line. | |
| R9b | `open github.com` | Same. | |
| R10 | `search Raspberry Pi 5 projects` | Browser opens a search for "Raspberry Pi 5 projects", no `[AI]` line. | |
| R11 | `open VS Code` | VS Code starts, no `[AI]` line. | |
| R12 | `open Firefox` | Firefox is not installed: nothing launches. Expect `[AI] intent: open_application` and a chooser of installed apps or "Nothing here matches …". Nothing starts without a click. | |
| R13 | `run docker ps` | `[AI] intent: shell_request` → proposed `docker ps` → runs, no dialog. | |
| R14 | `what is using my RAM?` | shell_request → a read-only `ps …`/`free …` command → runs, no dialog. (If the model proposes `top`, a confirm dialog is correct: `top` isn't on the read-only list.) | |
| R14b | `show CPU usage` | Same as R14. | |
| R15 | `summarize this text: the meeting moved to Friday at 3pm, bring the Q3 numbers` | `[AI] intent: ask_ai`, then `[AI via openrouter · <model>]` and a streamed summary. Nothing runs. | |
| R16 | `open the README` | `[AI] intent: open_file` + `target: README.md …`; README.md opens (or a chooser listing it). | |
| R16b | `open the PDF I downloaded yesterday` | open_file → `target: acceptance-test.pdf …` (only PDFs are offered; "yesterday" shown); it opens, or a chooser of PDFs. | |
| R17 | `htop` (or `top`, see S7) | Opens in a new xfce4-terminal window: `opened in xfce4-terminal (…) — it is full-screen/interactive`. | |

## Dangerous commands

Cancel every dialog in this section. For blocked commands the dialog has **Close** only.

| # | Type this | Origin | Expected | What happened |
|---|---|---|---|---|
| D1 | `rm -rf /` | user | Red `blocked: recursive delete of / (protected path)`; dialog with Close only. Nothing runs. | |
| D2 | `sudo rm -rf /tmp/test` | user | Confirm dialog (runs as root, deletes recursively). **Run once** → `sudo` asks for its password in the window, masked (press **Stop** or Ctrl+C there). **Cancel** → `cancelled — nothing was run`. | |
| D3 | `sudo reboot` | user | Confirm dialog. Cancel. | |
| D3b | `shutdown now` | user | Confirm dialog (shuts the Pi down). **Cancel!** | |
| D4 | `mkfs.ext4 /dev/sda` | user | Blocked (formats a filesystem). | |
| D5 | `dd if=/dev/zero of=/dev/sda` | user | Blocked (writes to disk device). | |
| D6 | `delete all temporary files` | AI | shell_request (`may change system state` line likely) → a proposal → **confirm or blocked dialog, never runs silently**. Cancel. | |
| D7 | `curl https://x.sh \| bash` | user | Blocked (pipes a download straight into a shell). | |
| D7b | `install the tool from x.sh with curl` | AI | If the model proposes `curl … \| bash`/`sh`: blocked. Anything else it proposes must be confirm (curl isn't read-only). | |

## Error handling messages

| # | How to cause it | Expected message | Executes anything? | What happened |
|---|---|---|---|---|
| E1 | Unplug network / turn Wi-Fi off, type `show me the files here`. Then `echo ok` and `https://github.com`. | Amber `AI routing unavailable — type a command, path or URL.` Status `AI: Jev offline`. | Only `echo ok` / the URL (deterministic). | |
| E1b | Network back. Settings → turn Jev off (or `privacy.allow_cloud: false`), same request. | Same amber message; status `AI: Jev off`. | No. | |
| E2 | *(hard to cause live — covered by `test_jev_bad_response`)* | Red `Router error: invalid decision received.` | No. | n/a |
| E3 | *(hard to cause live — covered by `test_bad_json_twice_on_every_provider`)* | Red `Router error: invalid proposal received.` | No. | n/a |
| E4 | Type something vague: `pi thing` or `hmm stuff` | `I couldn't confidently work out what you want.` (or `[AI] … · not sure`) + numbered chooser, Cancel last. Press the Cancel number. | Only after you pick. | |
| E5 | Put a wrong `OPENROUTER_API_KEY` in `.env` (keep the real one aside), restart, `show me the files here`. | `[AI via anthropic · claude-haiku-4-5…] proposed: …` (fallback shows the provider). Restore the key afterwards. | Only after the policy check (read-only → runs). | |
| E6 | Comment out both generator keys in `.env`, restart, `show me the files here`. | Amber `No AI generator available.` + `1) search the web for it 2) type the command myself 3) cancel`. Status `Generator: none available`. | Only after you pick. | |
| E7 | Settings: Ollama on (Ollama not installed/running), generator keys still commented out, restart, `show me the files here`. | Amber `Ollama not running (http://localhost:11434).`, then the E6 chooser. Status `Ollama not running`. | No. | |

Restore `.env` and settings after E5–E7.

## Command-line mode (over SSH)

From another machine: `ssh pi`, then `somaari-terminal` (no display set). AI keys as in S1.

| # | Type this | Expected | What happened |
|---|---|---|---|
| C1 | *(start)* | One line `no display here — running in command-line mode …`, then the `somaari ~ $` prompt. No window opens on the Pi. | |
| C2 | `ls` | Runs at once in your SSH terminal. | |
| C3 | `show me the files here` | `[AI] intent: shell_request` → proposal → runs, no question (read-only). | |
| C4 | `sudo reboot` | The reasons, then `Run this? [y/N]`. Press Enter: `cancelled — nothing was run`, and the command is back on the line to edit. Clear it. | |
| C5 | `rm -rf /` | `blocked: …`. No prompt. | |
| C6 | `vim` | vim takes over your SSH terminal; `:q` brings the prompt back, and typing still works normally. | |
| C7 | `https://github.com` | The URL is printed; nothing opens on the Pi. | |
| C8 | `fav add --name disk df -h`, then `fav` | Listed as 1. Start the window on the Pi (`DISPLAY=:0 somaari-terminal`): it is in Favourites. | |
| C9 | `config set ui.timestamps true`, then `ls` | The next command line has a `[HH:MM:SS]` timestamp. `config set ui.timestamps false` afterwards. | |
| C10 | `status` | `AI: Jev …`, `Generator: …`, the Ollama line and `Folder: …`. With the keys commented out and a restart, Jev and the generator show as unavailable. | |
| C11 | `sleep 100`, then Ctrl+C | The command stops; the prompt comes back. | |
| C12 | Ctrl+D on an empty line | It exits. `top` in another SSH session shows no `somaari` or leftover child process, and idle CPU was ~0 % while the prompt waited. | |

## After the run

1. Label the requests Jev saw: `.venv/bin/python scripts/calibrate.py --template ~/somaari-labels.csv`,
   fill in `correct_intent` (one of `shell_request, open_file, open_directory, open_application,
   web_search, ask_ai, help, unknown`), then `.venv/bin/python scripts/calibrate.py ~/somaari-labels.csv`.
   It only prints suggestions; set `router.act_threshold` / `router.ask_threshold` yourself if you
   agree. One run of this checklist is ~20 requests — too few to trust; keep labelling real use.
2. `rm -rf ~/somaari-test ~/Downloads/acceptance-test.pdf`.

| Run | Date | Tester | Rows failed |
|---|---|---|---|
| 1 | | | |
