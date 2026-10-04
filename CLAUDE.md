# somaari-ai

PySide6 "smart terminal" for Raspberry Pi 5 (Twister OS, XFCE, ARM64, 8GB, Python 3.11+).
Plan: docs/BUILD-PLAN.md — work only on the stage named. Design: docs/ARCHITECTURE.md (read when touching routing, security or AI).

Names: app/command/repo/XDG dirs/.desktop = `somaari-ai`; Python package = `somaari_ai` (src/somaari_ai).

## Commands
- Setup: `./install.sh` (before Stage 11: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`)
- Run: `./run.sh` · from SSH: `DISPLAY=:0 ./run.sh`
- Test: `QT_QPA_PLATFORM=offscreen .venv/bin/pytest`
- Lint: `.venv/bin/ruff check . && .venv/bin/ruff format .`
- Push: `scripts/ship.py` (never plain `git push`): bumps the patch version, commits "Version X.Y.Z", pushes. `minor`/`major`/`X.Y.Z` for bigger bumps; no tags (tag by hand to release).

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
