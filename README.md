# somaari-ai

Smart terminal for Raspberry Pi 5 (PySide6, X11). See `docs/BUILD-PLAN.md` and `docs/ARCHITECTURE.md`.

Dev setup (until `install.sh` exists in Stage 11):

```sh
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m somaari_ai --check
QT_QPA_PLATFORM=offscreen .venv/bin/pytest
```

## Privacy: what goes to AI services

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
- `privacy.share_filenames: false` — candidates go without their names
  (`PDF, 1.2 MB, modified yesterday, in Downloads`); picking still works, less precisely.
- `privacy.share_paths: true` — send full paths instead of folder names (off by default).
- `privacy.allow_cloud: false` — no AI calls at all (Jev, OpenRouter, Claude). Ollama (local, off by
  default) is only used when `ollama.enabled: true`; it is never started or asked to download models.
- Locally, `~/.local/share/somaari-ai/logs/jev-decisions.jsonl` records each AI decision for
  tuning: your text (with secrets masked), the answer and its numbers, and for `open …` only the
  chosen id, never file names or paths. Turn it off with `jev.log_decisions: false`.
