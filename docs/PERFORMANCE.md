# Performance (Stage 12)

Measured 2026-09-29 on the Pi 5 (8 GB, ARM64, Twister OS/XFCE on X11, Python 3.11,
PySide6 6.8), with n8n/Docker running as usual (load average ~0.1, ~2.2 GiB free,
1.1 GiB swap in use). Every run used throwaway XDG dirs, so default settings apply.

Reproduce with `scripts/perf_bench.py` (see its docstring). In the real app, `--profile`
prints the same timings:

```
./run.sh --profile            # or DISPLAY=:0 ./run.sh --profile from SSH
profile: startup gui modules imported 450.6 ms (cpu 446)
profile: startup first frame (idle) 979.4 ms (cpu 555) · rss 90 MB
profile: input #2 shell/user: · route 0.8 · policy 1.3 · job started 2.0 · first output 10.9 · done 11.6 ms · rss 96 MB
```

Startup times count from process start (read from `/proc`), so they include the
interpreter and imports. `cpu` is CPU time used so far. When wall time runs well ahead of
CPU time, the app is waiting (on disk or the X server), not working. Input lines never
contain what was typed.

## Targets

| Target | Result | Met |
|---|---|---|
| Window visible < 2 s | 1.41 s cold, 0.98 s warm (median of 10); worst cold run 2.40 s | yes (median) |
| Detector < 100 ms | worst first call 7.8 ms; typical 0.01–0.2 ms | yes |
| Builtins start immediately | median 0.9 ms Enter → done | yes |
| Direct shell starts immediately | job started 2.0 ms, first output 10.9 ms (median) | yes |
| URL/file open immediately | detached launch ~1 ms after Enter | yes |
| AI async, visible state, Stop | "Routing…" at 1.7 ms, "Thinking…" at 0.5 s (after Jev); Stop tested | yes |
| Idle CPU ~0 % | 0.10 % of one core over 60 s (0.06 s CPU) | yes |
| No leftover children after close | none (including a command still running at close) | yes |
| RSS near Qt baseline + lazy modules | 90 MB idle; 103 MB flat after 200–400 commands; 144 MB after AI calls | yes, after the fixes below |

## Startup (ms since process start, 10 runs each, `DISPLAY=:0`)

| Phase | Cold median | Warm median | Warm CPU |
|---|---|---|---|
| `main()` reached (interpreter + config/pydantic/yaml imports) | 270 | 210 | 207 |
| config loaded | 307 | 248 | 239 |
| GUI modules imported (PySide6, main window, tree-sitter…) | 650 | 451 | 446 |
| QApplication | 692 | 465 | 458 |
| window built | 758 | 512 | 504 |
| `show()` returned | 775 | 521 | 510 |
| window exposed (mapped by X/xfwm4) | 1392 | 966 | 544 |
| first frame painted, event loop idle | **1411** | **979** | 555 |

- "Cold" first drops the venv, source and Python stdlib from the page cache
  (`posix_fadvise(DONTNEED)`, no root needed). Pages other processes have mapped stay cached,
  so a first launch after boot can be a bit slower.
- Between `show()` and expose, ~450 ms of wall time passes but only ~30 ms of CPU. The app is
  waiting for X/xfwm4 to map the window. Offscreen, the same gap is 4 ms. One cold run and
  one warm run in the first measurement took ~2.0–2.4 s, with the extra second spent in
  that same wait. The app can't do anything about that time.
- AI SDKs are not imported at startup (tested: `typesafe_sdk`, `httpx2` and `anthropic` are
  absent after the window shows). The app index and bash parser load on the worker pool.
  Turning both off changed nothing, so they don't delay the first frame.
- No startup code changed in this stage: nothing missed the target.

## Routing and per-input latency (`perf_bench.py detector` / `inputs`)

`router.route_local` (builtins + detector) on the Part E inputs, 50 repeats after the first
call:

| | first call | median | max |
|---|---|---|---|
| slowest input (`open ~/Documents/report.pdf`, first path stat) | 7.8 ms | 0.05 ms | 0.07 ms |
| all others | ≤ 0.3 ms | 0.01–0.17 ms | ≤ 0.2 ms |
| `security.validate` over the same inputs | | 0.3 ms | 2.6 ms |

Startup warm-ups on the worker pool: app index 22 ms, bash parser 1.4 ms.

From Enter, over 100 inputs (offscreen):

| Route | Steps (median ms) | Done (median / max) |
|---|---|---|
| builtin | route 0.4 | 0.9 / 16.5 |
| shell (detector) | route 0.8 · policy 1.3 · job started 2.0 · first output 10.9 | 11.6 / 283 (`ls -la /usr/bin`, `seq 1 20000`) |
| url / file / app | route 0.4 · launched 1.0 | 1.3 |

The ~10 ms to first output covers starting `bash -c` in a PTY on the worker pool and the
signal hop back to the GUI thread. Output from longer-running commands is also batched every
30 ms (deliberate: a chatty command can't flood the GUI thread).

### Output view rendering (2026-10-17)

Each output batch is drawn in one `QTextDocument` edit block, so the document is laid out and
the scrollback trimmed once per batch instead of once per colour span. GUI-thread time to draw
output (offscreen, 4 KiB chunks, median of 5; identical text and formatting before and after):

| Output | Before | After |
|---|---|---|
| 3 000 coloured lines (`ls --color` style, 6 spans per line) | 1 446 ms | 317 ms |
| 2 000 progress-bar redraws (`\r`) | 333 ms | 72 ms |
| `seq 1 20000` (one span per chunk) | 198 ms | 195 ms |

Startup, idle CPU, RSS and per-input latency were unchanged by this (remeasured).

## AI calls (live, `perf_bench.py ai`, 4 requests)

| Step (ms from Enter) | shell_request (3) | ask_ai (1) |
|---|---|---|
| "Routing…" shown | 1.7 | 1.7 |
| Jev answered, "Thinking…" shown | 494 (336–667) | 478 |
| proposal / first token | 6 021 (3 618–6 791) | 12 494 |

Jev is fast. `openrouter/free` is slow and variable: it picked a different model each time,
and one request failed on both providers. The GUI stays responsive the whole time, and Stop
abandons the wait.

## Memory (RSS)

| When | Before fixes | After fixes |
|---|---|---|
| idle after startup | 89 MB | 89–90 MB |
| after 20 commands | 95 MB | 96 MB (scrollback fills to its 5000-line cap) |
| after 100 commands | 102 MB, rising | 100 MB |
| after 200 / 400 commands | 107 / 114 MB, rising ~60 KB per command | 103 / 103 MB, flat |
| after 4 AI requests | — | 140–144 MB |

Lazy-loaded modules, measured on their own: `typesafe_sdk` + `httpx2` +9 MB (on the first Jev
call), `anthropic` +26 MB more (only when a Claude fallback happens; tested). The ~50 MB jump
in the AI run is those SDKs plus pydantic models and TLS. The first request there fell back
to Claude, which is why `anthropic` was loaded. (2026-10-23: the `anthropic` SDK is gone; the
Claude fallback now uses httpx2 like OpenRouter, so it adds no import. See docs/DECISIONS.md.)

### What grew without bound, and the fixes

1. **Every finished background job stayed in memory**, including what its closure captured:
   the command runner and a copy of the environment for each command, a `Turn` per history
   save, and so on. That was 223 live workers after 80 commands, and 81 `Turn`s while the
   history ring holds 50. There were two causes:
   - PySide's `QThreadPool.start(runnable)` keeps a Python reference to every runnable for
     the pool's lifetime.
   - Slots connected as lambdas that capture the worker form a cycle through the C++
     connection, and Python's GC can't see that cycle.

   Fix (`gui/worker.py`): the pool starts `worker.run` (a callable, which PySide releases
   after the run). Once `done` has been delivered, `Worker.release()` drops the job and
   `deleteLater()`s its signals object, which removes the connections and the lambdas they
   hold. After the fix: 0 workers retained and `Turn`s capped at 50.
2. **In-memory Up/Down recall** grew by one entry per command; only the saved file was capped.
   It is now capped at `history.max_commands` (1000) as well.

Checked and already bounded: scrollback (`terminal.scrollback_lines`, undo off), turns
(`history.max_turns`), per-command output summary (first/last 3 lines), "summarise that"
tail (`privacy.output_chars`), app log and Jev decision log (rotating files), `turns.jsonl`
(rotated at its size cap), command history file (trimmed at load).

## Idle and shutdown

- Idle CPU 0.10 % of one core over 60 s on the real display (3 threads). The remaining ticks are
  probably the input cursor blinking (not verified). There is no polling: the Ollama timer only runs when Ollama
  is enabled.
- Leftover processes (`perf_bench.py children`): a background `sleep … &` and a
  `(sleep … &)` subshell were both gone once their command ended (the executor sends SIGHUP
  to the group). A `sleep` still running at close was stopped, and close took 1 ms. Nothing
  was left afterwards.

## Command-line mode (Stage 16, 2026-11-11)

Measured on this Pi 5 through a pseudo-terminal, no display set, AI routing off, 6 starts.

| What | Result | Target |
|---|---|---|
| Process start → prompt shown | 280–294 ms | < 500 ms |
| RSS idle at the prompt | 34 MB (GUI: 89–90 MB) | well below the GUI |
| RSS after 20 commands | 35 MB | flat |
| Threads at the prompt | 1 | no background threads |
| CPU over 10 s idle at the prompt | 0.00 s | ~0% |
| Qt modules loaded | none (tested) | none |

The first AI request adds the lazy `typesafe_sdk` + `httpx2` import (about +9 MB), as in the GUI.
While a command runs there is one extra thread, blocked in `select()`; it ends with the command.
