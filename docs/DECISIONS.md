# Decisions

Running log of non-obvious design choices. Format: date — decision — reason.

## Dependencies

- 2026-09-27 — Depend on `PySide6-Essentials>=6.8,<6.9`, not the `PySide6` meta-package. — Essentials
  has QtCore/QtGui/QtWidgets, which is all we use; it skips ~129 MB of Addons (venv 327 MB vs ~589 MB).
  Capped below 6.9 because this Pi runs Debian 12 (glibc 2.36): pip tops out at 6.8.0.2 for aarch64
  (`manylinux_2_31` wheels); later wheels need a newer glibc. Revisit if the OS moves to Debian 13.
- 2026-09-27 — pydantic v2 — typed, `extra="forbid"` validation at config and (later) AI boundaries.
- 2026-09-27 — PyYAML (`safe_load` only) — human-editable config files.
- 2026-09-27 — python-dotenv — load API keys from `.env` (used from Stage 6); tiny, no deps.
- 2026-09-27 — platformdirs — XDG config/data paths without hard-coding the home directory.
- 2026-09-27 — Dev: pytest, pytest-qt (`qt_api = pyside6`), ruff (lint + format; `S` bandit rules on).
- 2026-09-27 — Build backend: setuptools with a `src/` layout — standard, no extra tool to install.
- 2026-09-27 — Bash parser for security.py: `tree-sitter` 0.26 + `tree-sitter-bash` 0.25 (MIT,
  aarch64/cp311 manylinux wheels, ~3.7 MB installed, ~80 ms cold import, ~1 ms per validate warm),
  not `bashlex` (0.18). — Both were evaluated on the Pi against the tricky inputs. bashlex is GPLv3+,
  last released 2023, and fails to parse `time …`, `[[ … ]]`, `case`, `$(( ))` and `coproc`, so those
  would always need confirmation when typed and be blocked from AI. tree-sitter parses the full
  grammar; the cost is our own quote-removal code (`_Analysis.value`), which treats any node type it
  doesn't know as "computed at run time" (fails safe). Imported lazily; `security.warm()` runs on
  the worker pool at window start.

## Config

- 2026-09-27 — `config/default.yaml` is read from the repo (path relative to the package), not bundled
  as package data. — The app ships as an editable install from the repo (venv + install.sh). If the
  file is missing, the Pydantic defaults are used; a test keeps the YAML and the model defaults equal.
- 2026-09-27 — Overlay merge: nested mappings merge, lists replace. — Lets a user change one key
  without copying a section, while list settings (e.g. browser fallbacks) stay predictable.
- 2026-09-27 — Config models are frozen and `get_config()` is cached (`get_config.cache_clear()` to
  reload). — One immutable snapshot per load; no module mutates shared settings.
- 2026-09-27 — `security.extra_blocked_patterns` can only add to the hard-block list. — Config must not
  be a way to weaken the policy.
- 2026-09-27 — Generator order: OpenRouter `openrouter/free` first, Claude API fallback
  (`generator.providers: [openrouter, anthropic]`). — Use the free tier first; Claude only when the free
  answer fails or is unusable. `openrouter/free` (Free Models Router) confirmed on openrouter.ai: it
  picks a free model per request (quality/JSON discipline vary, rate-limited, some free providers
  may log prompts), so Stage 8 must validate output strictly and fall back on bad answers, not only
  on network errors. `privacy.allow_cloud: false` still disables both.
- 2026-09-27 — The Anthropic model id stays `null` until verified in Stage 8. — Don't guess ids.
- 2026-09-27 — No Jev thresholds in config. — CLAUDE.md: they live only in `ai/jev_questions.py`.

## Redaction and logging

- 2026-09-27 — `-p<pass>` is only masked in mysql/mariadb commands and `sshpass -p`. — Elsewhere `-p`
  means ports/parents (`ssh -p2222`, `mkdir -p`, `cp -pr`); masking those would make logs useless.
- 2026-09-27 — High-entropy rule: token ≥24 chars from `[A-Za-z0-9+_=-]`, ≥2 upper, ≥2 lower, digits in
  ≥2 separate runs, Shannon entropy ≥3.8; pure hex/UUIDs excluded. — Catches opaque keys without
  masking git hashes, checksums, wheel names or `CamelCaseNames2024`. Trade-off: all-lowercase or
  pure-hex secrets without a known prefix or a secret-named variable are not masked.
- 2026-09-27 — Colon form (`name: value`) skips the bare words `pass`/`pwd`. — Avoids masking output
  like `Tests pass: 12`. `KEY`-named fields (e.g. "sort key: name") may still be over-masked; accepted.
- 2026-09-27 — Logging goes to the `somaari_ai` logger tree only (propagate off), JSONL with UTC ms
  timestamps; redaction runs on the final formatted message and tracebacks. — Third-party libraries
  can't bypass redaction by writing to our file, and `%`-args are redacted after interpolation.
- 2026-09-27 — `--check` is read-only (creates no dirs) and exits 2 on invalid config. — Safe to run
  anywhere; a non-zero code makes a broken user config visible to scripts.

## GUI

- 2026-09-27 — Background work uses a private `QThreadPool` (2 threads) + `QRunnable` `Worker` with a
  signals object; callers connect signals *before* `pool.start()`. Cancellation is cooperative
  (`threading.Event`, `ctx.sleep()` returns early). — No extra QThread subclass per job; connecting
  first avoids losing early output emitted before the connection exists.
- 2026-09-27 — `Worker` lives in `gui/`, not core. — Core (executor etc.) stays Qt-free; the GUI wraps
  core calls in workers. Job exceptions are logged and reported through `redact_text`.
- 2026-09-27 — Ctrl+C always means stop, even with a selection; copy is Ctrl+Shift+C (output
  selection first, else input selection). — Matches terminal convention; no ambiguous double role.
- 2026-09-27 — All keys are handled by the command input; the read-only output forwards any key it
  doesn't use (PageUp/Down, Ctrl+Home/End, Ctrl+Shift+C) to the input. — One place for key logic;
  typing after clicking in the output still lands in the input.
- 2026-09-27 — Ctrl+Shift+V pastes as a single line (newlines → spaces); Ctrl+D with text deletes the
  character under the cursor. — The input is single-line; a pasted newline must never act as Enter.
- 2026-09-27 — Font: configured family if installed (case-insensitive), else DejaVu Sans Mono →
  Liberation Mono → Noto Sans Mono → FreeMono, else Qt's system fixed font. — `QFontInfo.fixedPitch()`
  is unreliable here (fontconfig maps `Monospace` to Noto Sans Mono and reports it proportional).
- 2026-09-27 — Prompt uses `getpass.getuser()`, short `socket.gethostname()`, `Path.home()` for `~`;
  cwd is the launch directory until the session cwd arrives with builtins. — No hard-coded user/host.
- 2026-09-27 — `app.run()` sets SIGINT to default and refuses to start without DISPLAY/WAYLAND_DISPLAY/
  QT_QPA_PLATFORM. — Ctrl+C in the launching SSH shell quits (Qt never returns to Python for signals);
  a missing display gives a clear hint instead of a Qt abort.
- 2026-09-27 — Command history is in memory only for now. — Persistence belongs with history.py.

## Executor and builtins (Stage 3)

- 2026-09-27 — Two PTYs per command: stdin+stdout on one, stderr on another. — A single PTY merges
  the streams; a plain pipe for stderr would make programs (git progress, coloured errors) see a
  non-tty. Trade-off: stdout/stderr written within the same few ms may reach the view in either order.
- 2026-09-27 — Event loop uses `selectors` over both PTY masters + `os.pidfd_open()` (exit) + a
  self-pipe written by `stop()`. — No polling; timeouts only for 30 ms output coalescing (keeps a
  chatty command from flooding the GUI thread) and stop deadlines. pidfd needs Linux ≥ 5.3.
- 2026-09-27 — Stop: SIGINT → SIGTERM → SIGKILL to the process group, `terminal.stop_grace_s` apart.
  After a normal exit, leftover group members (e.g. `cmd &`) get SIGHUP, like closing a terminal;
  `nohup` jobs survive. — Nothing a command starts outlives it silently.
- 2026-09-27 — PTY slave: `ONLCR` and `ECHO` off, size from the view's columns/rows. — Output keeps
  plain `\n`; nothing is ever typed into the PTY in this stage.
- 2026-09-27 — New input while a command runs is refused (message + the text stays in the input),
  not queued. — A queued command running later in a possibly changed state is surprising.
- 2026-09-27 — Child env: the app's env minus TYPESAFE/ANTHROPIC/OPENROUTER keys and COLORTERM,
  plus TERM=xterm, PAGER/GIT_PAGER/SYSTEMD_PAGER=cat. — Keys loaded from .env later must never reach
  commands; a pager inside the non-interactive view would wait for keys forever; 16-colour TERM
  matches what the view renders.
- 2026-09-27 — ANSI: SGR subset only (reset, bold, 16 fg colours; 256-colour indexes < 16 mapped);
  every other escape stripped. Lone `\r` makes the next text replace the current line. — Enough for
  ls/git/grep colours and progress bars without a terminal emulator.
- 2026-09-27 — Builtins run only for simple lines (no operators, redirection, `$(…)`/backticks); a
  small quote-aware word splitter handles quotes, `$VAR`/`${VAR}`, `~` (also after `=`/`:` in
  assignments) and globs. — `cd x && ls` is left to bash rather than half-emulated; shlex alone loses
  the single/double quote difference needed for `export A='$x'`.
- 2026-09-27 — `cd` is logical (`os.path.normpath`, symlinks kept), like bash's default.
- 2026-09-27 — Handoff: `terminal.handoff_programs` (always) and `terminal.handoff_programs_no_args`
  (only when bare: python, bash, …). Every pipeline/list segment is checked (`ps aux | less`), after
  skipping `VAR=x` prefixes; a segment starting with `sudo` hands off with `--hold` so the output
  stays visible. — Two lists keep the "no arguments" rule in config instead of code; a pager at the
  end of a pipe would otherwise hang the view.
- 2026-09-27 — xfce4-terminal gets `--working-directory <cwd> [--hold] -x <shell> -c <cmd>`; other
  terminals get `-e <shell> -c <cmd>` with the cwd from Popen. Launches use `start_new_session` and
  are reaped on the next launch. — No shell=True; the terminal outlives the app if the app closes.
- 2026-09-27 — `Worker(on_cancel=…)` hook. — The executor blocks in `select()`, not `ctx.sleep()`;
  the hook wakes it via `CommandRunner.stop()` for both the Stop button and window close.

## Detector and openers (Stage 4)

- 2026-09-27 — `detect()` order: builtins → URL → existing path → search prefix → application →
  shell → None. Verbs `open/show/visit` and `open/launch/start` are claimed up front; an unresolved
  `open X` returns None instead of falling to the shell. — On this Pi `/usr/bin/open` is xdg-open, and
  `look`/`who` are real commands: without claiming verbs, `open Firefox` or `look up x` would run.
- 2026-09-27 — Shell decisions carry `source="user"`; everything else `source="detector"`. — The command
  text is exactly what was typed; Stage 5's origin-aware policy keys on it.
- 2026-09-27 — `RouteDecision` is `strict`, `extra="forbid"`, frozen, with per-intent required fields;
  url targets must be http(s). — The same model will validate Jev/generator output; strict mode still
  accepts enum strings from JSON (`model_validate_json`).
- 2026-09-27 — Bare domains need a TLD from a curated list that leaves out file extensions (md, py, sh,
  so, rs, pl, zip, mov). An existing path always beats a URL. localhost/IPv4 only with a port or path.
  — `README.md` or `setup.py` must never open a website; a bare IP may be a ping target.
- 2026-09-27 — Bare paths (no verb) are opened only if they exist, aren't executable files and their
  first word isn't a command on PATH. Verb forms also try `~/X` and a case-insensitive name in cwd,
  then home; a path-like argument that doesn't exist gives `not found: …`, never a guess. — A folder
  named `git` must not hijack `git status`; `./script.sh` runs; `open downloads` finds `~/Downloads`.
- 2026-09-27 — Prose heuristic (`looks_like_prose`): after the program, tokens with flags, paths,
  globs, digits, quotes, operators, existing paths, ≤2-char words or a known subcommand are
  shell-like; alphabetic words are "plain". Prose if the input ends with `word?`, or ≥2 plain words
  include a stopword, or ≥3 plain words include a Capitalised one, or 3 plain words in a row. Programs
  that take names (ls, cp, grep, …) or a known subcommand (`apt install`) only use the stopword/`?`
  rules; free-text programs (echo, printf, …) are never checked. — `find Raspberry Pi Python
  tutorials` is prose and `find . -name '*.py'` is shell; `apt install htop vim curl git` stays shell.
  When unsure, the line is left to Jev rather than run: a missed command is a retype, a sentence
  run as a command could do damage.
- 2026-09-27 — Program names containing `/` are resolved against the session cwd, not with
  `shutil.which`. — `which("./x")` checks the process cwd, which differs from the session's after `cd`.
- 2026-09-27 — App registry = config aliases (only if the command is installed) + `.desktop` entries
  from `$XDG_DATA_HOME/applications` and `$XDG_DATA_DIRS/*/applications` (one directory each, not
  recursive), matched by Name, file id, or a first word that only one app has (`brave`). Hidden,
  NoDisplay, Terminal=true and uninstalled (TryExec/Exec) entries are skipped. Desktop apps start with
  `gio launch <file>`. The index (~100 files, ~80 ms cold) is built on a worker at startup. — Covers
  apps without aliases; `gio` handles Exec field codes correctly.
- 2026-09-27 — `open_path` refuses executable files and `.desktop` files; `open_url` only takes
  http(s). All launches go through `openers.spawn_detached` (own session, no stdio, no shell, reaped
  later). — xdg-open must never run code; one place to mock in tests (autouse conftest fixture).
- 2026-09-27 — Config: `browser.opener` → `browser.command` (null = xdg-open; `fallbacks` only when
  xdg-open is missing); `search.engine_url` → `search.engine` + `search.engines`
  (duckduckgo/google/bing/brave, https only); prefixes have no trailing spaces. — Named engines are
  easier to switch; no user config existed yet, so nothing breaks.
- 2026-09-27 — `which` lookups are injectable and resolved per call (`which_fn=None` →
  `shutil.which`). — Tests control what counts as installed; results don't depend on this Pi.

## Security policy (Stage 5)

- 2026-09-27 — `validate(command, origin, ctx, ai_risk_hint=False)` is the only gate into the shell;
  `MainWindow.run_shell` calls it for every command, typed ones included. Verdict = the maximum over
  every finding (allow < confirm < block). `ai_risk_hint` is a bool (thresholds stay in
  `ai/jev_questions.py`) and can only raise allow → confirm. — The policy has to be final: no
  argument, config value or AI field can lower a verdict.
- 2026-09-27 — The walk records every `command` node, including inside pipelines, lists, subshells,
  `{ }`, if/for/while/case, function bodies, `$( )`, backticks, `<( )` and unquoted heredocs, and it
  unwraps `sudo/doas/pkexec/su -c`, `command/builtin/exec/env/nice/nohup/timeout/stdbuf/ionice/
  setsid/time/xargs/watch/coproc`, `sh|bash|zsh|dash -c STR` and `eval` (strings re-parsed, depth
  ≤ 4), plus `find -exec` commands. — `"r""m" -rf /`, `sudo bash -c 'rm -rf /'` and
  `find / -exec rm {} +` are all the same command.
- 2026-09-27 — Words are evaluated like bash would: quotes and escapes removed, `$'\x72m'` decoded,
  `~` and `$VAR`/`${VAR:-x}` expanded from the **session env**, with unset → "". Assignments earlier
  on the line (`X=/; rm -rf $X`) and `cd`/`pushd` are tracked in order, scoped to subshells and
  pipeline stages. Anything else (`$(…)`, `$1`, arithmetic, brace expansion, `~otheruser`, cwd
  after `cd $X`) counts as *computed*. — The session env is exactly what the child gets, so
  `rm -rf "$UNSET/"` is `rm -rf /`. A computed target can't be proven protected, so it is left to
  the confirm rules instead of guessing.
- 2026-09-27 — A computed command name or script body (`$(echo rm) -rf /`, `bash -c "$1"`):
  user → confirm, **AI → block**. — The spec says AI "else confirm", but AI output with an
  obfuscated command name is never legitimate and a person can't review what it will run.
  Unparseable AI text and AI text with control characters are also blocked; for the user they need
  confirmation. Empty AI proposals are blocked.
- 2026-09-27 — When tree-sitter reports an error, a fallback scan (regexes + `shlex` tokens per
  `; | &` segment) still runs the hard-block rules. — `echo "unterminated; rm -rf /` must not
  slip through as "just confirm".
- 2026-09-27 — Protected paths: `/`, `~`, `/home`, `/root`, `/etc`, `/usr`, `/boot`, `/boot/firmware`,
  `/bin`, `/sbin`, `/lib*`, `/var`, `/opt`, `/srv`, `/dev`, `/proc`, `/sys`, `/run`, `/mnt`,
  `/media` + `security.protected_paths`. A recursive rm/chmod/chown target is blocked if it equals a
  protected path, is an **ancestor** of one, or is a glob whose directory part is one (`/*`, `~/*`,
  `/e*`, `*` in ~). Paths are normalised with `posixpath.normpath` against the command's cwd, with
  **no realpath**. — validate() must do no I/O. A descendant (`rm -rf /etc/nginx`) only needs
  confirmation: sometimes intended, and it needs sudo anyway.
- 2026-09-27 — `find <protected root> -delete` (or `-exec rm/shred/unlink`) is blocked only
  without a narrowing predicate (`-name`, `-path`, `-mtime`, `-size`, …). — `find / -name '*.pyc'
  -delete` is a real cleanup; `find / -delete` is not. With a filter it is confirm (`find -delete`
  rule) for the user.
- 2026-09-27 — Writes to `/boot/…` are hard-blocked when done by redirect, `tee`, `dd of=`,
  `cp/mv/install/rsync/ln` destination, `rm`, `sed -i` or `truncate`; editors (`nano`, `vim`) are
  not. — The spec asks to block writes to /boot/firmware. This also blocks the common Pi idiom
  `echo … | sudo tee -a /boot/firmware/config.txt`: edit with `sudo nano` (external terminal)
  instead. Relaxing this later is a policy change, so ask first.
- 2026-09-27 — Disk devices: `^/dev/(sd|hd|vd|xvd)[a-z]`, `mmcblk\d`, `nvme\d`, `md\d`, `dm-\d`,
  `loop\d`, `/dev/disk/`, `/dev/mapper/` + `security.block_device_patterns`, blocked as a write
  target (redirect, `dd of=`, `tee`, `cp/mv` destination, `shred`). mkfs/mkfs.*/mke2fs/mkdosfs/
  mkntfs/mkexfatfs are always blocked; `mkswap` is not (swap files are normal on a Pi). Reading a
  device (`cp /dev/sda disk.img`) is fine.
- 2026-09-27 — Fork bomb = a function whose body calls itself through `|` or `&` (plus a text regex
  for the fallback). Download-to-shell = `curl|wget` in an earlier pipeline stage and
  `sh/bash/zsh/dash/ksh/fish/source/./eval` in a later one, or a shell/eval/source whose argument
  is a substitution containing curl/wget. `curl … | python3 -m json.tool` is allowed. — Target the
  real pattern without blocking everyday piping.
- 2026-09-27 — Confirm/allow/deny lists are **config patterns** (`patterns.py`):
  `program [word…] [-x] [--long] [-single] [$]  # reason`. `-x` matches inside short clusters,
  `--long` also matches `--long=…` and GNU abbreviations of ≥3 letters, and `$` means no more
  positionals. Matching is asymmetric: confirm/deny words may appear **anywhere in order**
  (`git -C x reset --hard`), allowlist words must be the **leading positionals**
  (`git -C x status` ≠ `git status`). — Each direction fails safe, and the lists stay tunable
  without code changes. Defaults live in `patterns.py` and are mirrored in default.yaml (an
  existing test keeps them equal).
- 2026-09-27 — Code rules that need argument semantics: `pip`/`pip3`/`python -m pip install` outside
  a venv (no `VIRTUAL_ENV`, `which` doesn't resolve under it, `--user` or
  `--break-system-packages`), and `kill -9/-KILL/-s KILL` targeting PID 1, 0 or a negative PID (a
  group, or `-1` = every process). Commands run per item by `xargs`/`find -exec` that delete need
  confirmation. — Patterns can't express these.
- 2026-09-27 — AI allowlist: `env`/`printenv` are **not** on it, `git branch` is `git branch $`
  (a name argument creates a branch), and `hostname $` likewise. AI commands also need confirmation
  for any wrapper, `VAR=x` prefix, variable assignment, write redirect (only `/dev/null` and fd dups
  are fine), substitution, `&` or function definition. — The session env drops our API keys, but
  other secrets in the environment would still be printed into the view.
- 2026-09-27 — The GUI shows blocked commands in the same dialog (title "Command blocked", reasons,
  a single Close button) as well as a `blocked: …` line in the output. The dialog is opened with
  `open()` (window-modal) and answered through `finished`. Enter/Return always rejects, even with
  focus on "Run once": approval takes a click, or Space on a focused button. Control and invisible
  Unicode characters are shown as `\uXXXX` in the command view. Cancel puts the command back in the
  input. — No nested event loop (`exec()`) on the GUI thread; what you read is what runs.
- 2026-09-27 — After approval, `result.privileged` (sudo/doas/pkexec/su anywhere in the parse, e.g.
  `(sudo ls)`) as well as `executor.handoff_reason` route the command to the external terminal, with
  hold=True. — `handoff_reason` only looks at segment starts; the parse is authoritative.

## Deferred

- Persistent history (history.py), Tab completion, real settings dialog content, live Jev status —
  later stages; Stage 2 only reserves the hooks.
- router, context, history — Stages 6–9.
- Detector: Jev for inputs it returns None for (`open the README`, prose), ask_ai/help intents,
  XDG user-dir bookmarks (`xdg-user-dir DOWNLOAD`), fuzzy app/file names — Stage 6+.
- Executor: typing into a running command (stdin forwarding), resize/SIGWINCH while running,
  managing background jobs, `cd` inside compound commands persisting, `history -c`. Stage 3 hands
  interactive programs off instead.
- Security (from Stage 5): symlink-aware targets (realpath is I/O; `/bin` → `/usr/bin` is not
  followed), shell alias expansion (aliases from ~/.bashrc don't apply to `bash -c` anyway), `sudo -s`/
  `-i` interactive shells are only "privileged" (what you type in them is not checked), pkill/killall
  signal rules, homoglyph detection beyond invisible characters, wiring Jev's destructive-risk answer
  into `ai_risk_hint` (Stage 6), AI-origin execution (Stage 8).
- `prompts/command_generator.txt` — Stage 8 (directory created, empty).
- Loading `.env` at startup — Stage 6, when the first key is needed.
- `install.sh`, `run.sh`, `.desktop` — Stage 11.
