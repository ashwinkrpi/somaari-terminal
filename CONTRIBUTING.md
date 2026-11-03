# Contributing

Thanks for helping. somaari-terminal targets **Linux on a Raspberry Pi 5 (X11) only for v1**;
Windows and macOS changes are out of scope for now.

## Setup

```sh
git clone https://github.com/ashwinkrpi/somaari-terminal.git
cd somaari-terminal
./install.sh --dev
```

## Test and lint

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format .
```

Tests run offscreen and never call live AI services or touch your real home folder.

## Pull requests

- Every change adds or updates tests; the suite and ruff must pass.
- Add one line to `CHANGELOG.md`: `- [date] <what> — <why>`.
- New dependencies need a reason in `docs/DECISIONS.md`.
- AI output must reach the shell only through `security.py`, and nothing may lower a verdict.
  See [docs/SAFETY.md](docs/SAFETY.md).
- Security issues: see [SECURITY.md](SECURITY.md), not public issues.
