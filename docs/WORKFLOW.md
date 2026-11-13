# somaari-terminal — Component workflows

How a typed line moves through the app, component by component. This is the "what calls what"
companion to [ARCHITECTURE.md](ARCHITECTURE.md), which covers the rules and the reasons behind them.
Diagrams are Mermaid, which GitHub and most Markdown viewers render.

## 1. Component map

```mermaid
flowchart LR
    subgraph GUI["gui/ (Qt, GUI thread)"]
        MW[main_window.MainWindow]
        TV[terminal_view]
        CD[confirm_dialog]
        SD[settings_dialog]
        SP[side_panel]
        WK[worker.WorkerPool]
    end
    subgraph CLIF["command-line mode (no Qt)"]
        CLI[cli.Cli]
        CC[cli_commands]
    end
    CTL["controller.Controller"]
    subgraph Core["core (no Qt)"]
        RT[router]
        BI[builtins]
        DT[detector]
        CA[candidates]
        CX[context]
        HI[history]
        SEC[security + patterns]
        EX[executor]
        OP[openers]
        CO[completion]
        SE[session]
        CFG[config]
        RD[redact]
        FV[favourites]
        SH[shell_history]
    end
    subgraph AI["ai/"]
        JC[jev_client + jev_questions]
        DL[decision_log]
        GEN[generator]
        ORC[openrouter_client]
        ANC[anthropic_client]
        OLC[ollama_client]
    end

    MW & CLI --> CTL
    CLI --> CC --> FV & CFG
    CTL --> RT --> BI & DT
    RT --> JC --> DL
    RT --> CA
    CTL --> GEN --> ORC & ANC & OLC
    CTL --> SEC --> EX
    CTL --> OP
    CTL --> CX --> HI
    CTL --> FV & SH
    MW --> WK
    MW --> TV & CD & SD & SP
    MW & CLI --> CO
    BI --> SE
```

`controller.py` decides what happens to each line; the window (`MainWindow`) and the
command-line prompt (`cli.Cli`) are two front ends that implement its `FrontEnd` protocol (show
a line, confirm, run a `Job`, hand off, open a target, …). Dependencies only go one way: front
ends import the controller, core and ai/, never the other way round. `app.py` is the only
non-GUI module that touches Qt, and it imports Qt lazily to start the window; command-line mode
never imports Qt.

## 2. Startup

```mermaid
sequenceDiagram
    participant U as somaari-terminal / run.sh / .desktop
    participant M as __main__.main()
    participant C as cli.run_cli()
    participant A as app.run()
    participant W as MainWindow
    U->>M: somaari-terminal [--cli | --check | --about | --version | --profile]
    M->>M: --version / --about / --check → print and exit
    alt --cli, or app.has_display() is false
        M->>C: run_cli() (one "no display here" line unless --cli)
        C->>C: config, logging, API keys, Controller; readline prompt (no Qt)
    else display set
        M->>A: run()
        A->>A: get_config() (default.yaml + ~/.config/somaari-terminal/config.yaml); ConfigError → exit 2
        A->>A: setup_logging + setup_decision_log (redacted JSONL)
        A->>A: envfile.load_api_keys() (only the 3 known keys)
        A->>W: import Qt + MainWindow, build, show()
        W-->>W: after show: security.warm() + Ollama probe (only if enabled) on the worker pool
        A->>A: app.exec() — the event loop
    end
```

`~/.local/bin/somaari-terminal` (made by `install.sh`) is a link to `run.sh`, which activates the
checkout's venv and runs `python -m somaari_terminal` with the same arguments.

Heavy modules (TypeSafe SDK, httpx2, tree-sitter) are imported the first time they
are used, not at startup.

## 3. The main input pipeline

Everything starts at `Controller.submit()` when Enter is pressed: the front end echoes the
prompt and line, and the command-line prompt first takes its own commands (`fav`, `!N`, `config`,
`status`, and the GUI-only words, which print "GUI only").

```mermaid
flowchart TD
    IN[Enter pressed] --> ECHO[echo prompt + line]
    ECHO --> EMPTY{blank?}
    EMPTY -- yes --> END0[done]
    EMPTY -- no --> EXP[expire any open chooser]
    EXP --> BUSY{a job running?}
    BUSY -- yes --> REFUSE["busy: … (text kept in input)"]
    BUSY -- no --> LOCAL["router.route_local() — GUI thread, fast"]
    LOCAL --> B{builtin?}
    B -- yes --> SHOWB[show builtin result: cd/export/clear/history/exit/help]
    B -- no --> D{detector decision?}
    D -- SHELL --> RS[run_shell&#40;typed, origin=user&#41;]
    D -- URL/FILE/DIR/APP/SEARCH --> OPEN[openers.*]
    D -- none --> AIR["route_with_ai() — worker pool (§5)"]
```

### Detector order (`detector.detect`)

1. A builtin word goes back to the shell path, so the detector never takes a builtin.
2. **URL**: the whole input, or `open/visit X`, as a single token.
3. **Existing path**: a bare path, or `open/show X`.
4. **Search prefix**, e.g. `search for …` or `google …`.
5. **Installed app**: `open/launch/start X`, or a bare alias such as `vs code`.
6. **Clear shell command**: an installed program that isn't prose. `open X` that matched nothing
   stops here so it never falls through to `/usr/bin/open`.

Anything the detector can't place goes to Jev.

## 4. Builtins and session

`builtins.run_builtin()` handles simple lines only: `cd`, `pwd`, `export`, `unset`, `clear`,
`history`, `exit`, `help` and `about`. They change the controller's `Session` (cwd and env), not
the app process. The prompt and status bar cwd update afterwards. Any line with pipes, redirects and so
on returns None and goes through the normal pipeline.

## 5. AI routing (Jev)

```mermaid
sequenceDiagram
    participant MW as Controller
    participant WK as Job (GUI: worker pool; CLI: inline)
    participant RT as router.route_ai
    participant J as JevClient
    participant G as Generator
    MW->>MW: jev_available()? no → "AI routing unavailable…" (amber), stop
    MW->>WK: start job, state = ROUTING
    WK->>WK: context.build_jev_state(request, os/desktop, folder, apps, recent_turns)
    WK->>G: available()  (config/keys; cached Ollama probe)
    WK->>RT: route_ai(text, state, client, cfg, gatherer, generator_ok)
    RT->>J: classify(state) — ONE request: intent Choice + destructive-risk Noul
    J-->>RT: JevDecision (or JevError → unavailable / bad-decision)
    RT->>RT: gate_for(confidence, act, ask) → ACT | CHOOSE | UNSURE
    RT->>RT: decision_log.record(...) → logs/jev-decisions.jsonl
    alt ACT and open_file/open_directory/open_application
        RT->>J: resolve_target (§6)
    end
    RT-->>WK: RouteOutcome
    WK-->>MW: finished → _on_ai_routed()
```

What `_on_ai_routed()` does with the outcome:

| Outcome | Result |
|---|---|
| UNAVAILABLE (no key, disabled, cloud off, offline, auth, 429) | amber message and status `Jev off`/`Jev offline`. Deterministic routing keeps working |
| ERROR (bad response) | red router error |
| ACT, but no generator for shell_request/ask_ai | "No AI generator available." plus a chooser (search / type / cancel) |
| ACT + shell_request | `generate_command()` (§7) |
| ACT + ask_ai | `answer()` (§8) |
| ACT + web_search / help | runs directly (query from the detector's prefix extractor, else the raw text) |
| ACT + open_* | open the resolved target, or show the target chooser |
| CHOOSE / UNSURE | (UNSURE adds "not sure") low-confidence chooser, ranked by Jev's probabilities |

Every answer first prints the grey `[AI] intent: … · 93%` block (`router.decision_lines`).
A Jev answer never becomes a shell command by itself.

## 6. Target resolution (open file / folder / app)

```mermaid
flowchart TD
    A[Jev: open_* at ACT] --> G["candidates.gather() — cwd depth 1–2, recent dirs,
    bookmarks, home folders, apps, history paths; ≤120, time-budgeted"]
    G --> L[labels built in code; ids c01…; names/paths only if privacy allows]
    L --> Q["2nd Jev request: Choice over ids + none, and an 'exists' Noul"]
    Q --> OK{"choice ≠ none AND conf ≥ act
    AND exists ≥ TARGET_EXISTS_THRESHOLD"}
    OK -- yes --> O["openers.open_path / launch_app (the candidate's own path)"]
    OK -- no --> CH["clickable chooser: top ≤5, href choose:&lt;serial&gt;:&lt;id&gt;"]
    CH --> CL[click or number key → only ids in this chooser's map]
    CL --> O
```

Jev can only choose from the ids we give it, so it can't make up a path. `open_path` still
refuses to open executables.

## 7. Command generation (shell_request)

```mermaid
sequenceDiagram
    participant MW as Controller
    participant WK as Job
    participant GEN as Generator
    participant P as Providers
    MW->>MW: build_generator_context (request, OS, shell, folder, recent_turns)
    MW->>WK: start job, state = THINKING
    WK->>GEN: generate_command(ctx, cancel)
    loop provider chain: OpenRouter openrouter/free → Claude haiku → Ollama (if enabled)
        GEN->>P: complete_json(system prompt, JSON ctx)
        alt invalid CommandProposal
            GEN->>P: retry once on same provider
        else any provider error
            GEN->>GEN: next provider
        else valid (incl. "cannot")
            GEN-->>WK: Proposal (final)
        end
    end
    WK-->>MW: _on_proposal()
    MW->>MW: "[AI via provider · model] proposed: cmd — why" + "edit instead (Alt+E)"
    MW->>MW: run_shell(cmd, origin="ai", ai_risk_hint = destructive ≥ threshold)
```

- "cannot" or an error means nothing runs. If every answer was invalid you get a red router
  error. If every provider was down you get an amber "AI generator unavailable — …".
- Alt+E, the edit link, or Cancel in the confirm dialog puts the command in the input. When it is
  sent from there, it is treated as user-typed.

## 8. Ask AI (answer streaming)

`answer()` builds the prompt from the request and recent turns. The redacted, ANSI-stripped tail
of the last command's output is added only for "summarise that"-style requests. The worker streams
a `[AI via …]` header and then text chunks into the view. The chain falls back only before the
first chunk arrives. **This path never executes anything.**

## 9. Security gate: `run_shell()`

Every shell command goes through here: detector SHELL, AI proposals, and "Run as shell command".

```mermaid
flowchart TD
    C[command + origin] --> V["security.validate() — tree-sitter-bash parse,
    expand, unwrap sudo/env/xargs/bash -c/find -exec"]
    V --> HB{hard-block match?}
    HB -- yes --> BLOCK
    HB -- no --> OR{origin}
    OR -- user --> U{privilege or user_confirm pattern?}
    U -- yes --> CONF[CONFIRM]
    U -- no --> ALLOW
    OR -- ai --> R{"every simple command read-only,
    no redirects/substitution/wrappers?"}
    R -- no --> CONF
    R -- yes --> H{ai_risk_hint?}
    H -- yes --> CONF
    H -- no --> ALLOW
    BLOCK["BLOCK: red 'blocked: …' + Close-only dialog (CLI: no prompt)"]
    CONF["CONFIRM: GUI ConfirmDialog (Cancel default, Enter never approves);
    CLI Run this? [y/N] (default No)"] -- Run once / y --> DISP
    CONF -- Cancel --> KEEP[command back into input]
    ALLOW[ALLOW] --> DISP["_dispatch()"]
```

The final verdict is the strictest across all findings (allow < confirm < block). Nothing can lower
a verdict: `ai_risk_hint` can only turn allow into confirm. Text that can't be parsed still gets a
fallback hard-block scan.

## 10. Execution

```mermaid
flowchart LR
    D["_dispatch()"] --> P{"handoff_reason(): full-screen program
    (also under sudo) or root shell?"}
    P -- yes --> T["GUI: launch_in_terminal() → xfce4-terminal
    CLI: runs on the user's own tty, terminal mode restored after"]
    P -- no --> R["CommandRunner (GUI: worker pool; CLI: inline):
    PTY per stream (stdout PTY = controlling tty), new process group"]
    R --> S[stdout/stderr chunks → TerminalView]
    I["GUI: Enter while running · CLI: keys as typed → write_input()"] --> R
    R --> M["password prompt (echo off) → masked input"]
    R --> F["footer (exit code, time) + OutputSummarizer → ResultSummary"]
```

- The runner is event-driven: it waits on pidfd for process exit and a self-pipe for Stop, so
  nothing polls.
- **Stop / Ctrl+C:** if the command is still running, SIGINT → SIGTERM → SIGKILL to the process
  group, with the grace period set by `terminal.stop_grace_s`. If Jev or the generator is still
  working (ROUTING/THINKING), the answer is abandoned and the prompt comes back at once. A
  streaming answer closes its connection.
- Only one job runs at a time. A new line sent while a job is busy is refused and kept in the input.

## 11. History and context

```mermaid
flowchart LR
    T["_begin_turn(): history.Turn (redacted input)"] --> RO[route + command noted]
    RO --> RS["ResultSummary: exit code, first/last 3 lines,
    listed files, things opened"]
    RS --> RING["TurnHistory ring (history.max_turns)"]
    RING -- history.persist --> J[history/turns.jsonl]
    RING --> RT["context.recent_turns() → Jev state + generator ctx"]
    RING --> RP["context.recent_paths() → candidates.gather() first"]
```

Up/Down recall and the History panel show the login shell's own history file (e.g.
`~/.zsh_history`); commands run here are appended to it, secrets masked, if
`history.save_commands` is on (a line typed with a leading space is never saved). Raw command
output is never sent to AI as context, and text holding a likely secret is never sent to AI at
all (it gets a local-only chooser).

## 12. Side workflows

- **Tab completion** (`completion.py`) runs on the worker pool. In command position it offers PATH
  executables and builtins. Elsewhere it offers files and folders. If the input changed in the
  meantime, the result is dropped.
- **Settings** (`settings_dialog.py`): the dialog calls `config.save_user_settings()`, which
  validates the merged config and writes only non-default values. It then calls
  `MainWindow.apply_config()`, which rebuilds the Jev and generator clients. API keys are never
  shown in the dialog.
- **Status bar** shows: run state · `AI: Jev …` · `Generator: …` · `Ollama: …` · cwd. Cloud status
  comes from the answers of calls the app already makes; cloud services are never pinged. Only
  Ollama is probed, and only when it is enabled: on show, then every 60 s while the window is
  visible.
- **Side panel** (`side_panel.py`): History lists recent commands from the input's recall;
  Favourites are kept in `favourites.json`. A row is only ever put into the input or submitted
  like typed input, so it goes through the same pipeline (§3) and security gate (§9).
  Everything is reachable from the keyboard; see [KEYBOARD-SHORTCUTS.md](KEYBOARD-SHORTCUTS.md).
- **Command-line commands** (`cli_commands.py`): `fav …` and `!N` stand in for the side panel,
  `config …` for the Settings window (same validation and file as `save_user_settings()`), and
  `status` for the status bar, checked only when typed. `fav run` and `!N` only put the command on
  the line, so it still goes through §3 and §9 when sent.
- **Openers** (`openers.py`) launch detached with no shell: http(s) URLs, files and folders via
  xdg-open (never executables), `.desktop` apps, and web search in the configured engine/browser.

## 13. Threading model

| Thread | Does |
|---|---|
| GUI thread | input, `route_local` (builtins + detector), `security.validate`, dialogs, rendering |
| Worker pool (`gui/worker.py`, QThreadPool) | Jev calls, target gathering, generator/answer, PTY command runs, completion, Ollama probe, `security.warm()` |

Workers send results back to the GUI thread through Qt signals (`output`, `finished`, `failed`,
`done`). A cancelled worker never emits `finished`, so a late answer from an abandoned job is
thrown away.

In command-line mode there is no pool: jobs run inline on the main thread while the prompt shows
`thinking…`, and Ctrl+C cancels them. While a command runs, one helper thread (`cli-input`,
blocked in `select()`) passes typed keys to its PTY and turns Ctrl+C into a stop; it ends with the
command. Nothing runs while the prompt waits.
