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
- 2026-09-27 — Generator model ids are `null` in default.yaml until verified in Stage 8. — Don't guess
  ids; Stage 8 confirms them against provider docs.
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
- 2026-09-27 — `:demo` input starts the fake 3 s job. — Temporary proof of responsiveness; remove when
  real execution lands.
- 2026-09-27 — `app.run()` sets SIGINT to default and refuses to start without DISPLAY/WAYLAND_DISPLAY/
  QT_QPA_PLATFORM. — Ctrl+C in the launching SSH shell quits (Qt never returns to Python for signals);
  a missing display gives a clear hint instead of a Qt abort.
- 2026-09-27 — Command history is in memory only for now. — Persistence belongs with history.py.

## Deferred

- Persistent history (history.py), Tab completion, real settings dialog content, live Jev status,
  session cwd — later stages; Stage 2 only reserves the hooks.
- Remove the `:demo` fake job once commands really execute (Stage 3).
- `models.py`, builtins, detector, executor, openers, security, router, context, history — Stages 3–9.
- `prompts/command_generator.txt` — Stage 8 (directory created, empty).
- Loading `.env` at startup — Stage 6, when the first key is needed.
- `install.sh`, `run.sh`, `.desktop` — Stage 11.
