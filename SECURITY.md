# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's
[private vulnerability reporting](https://github.com/ashwinkrpi/somaari-terminal/security/advisories/new)
(Security tab → "Report a vulnerability"). Don't open a public issue.

Useful to include: the version (`.venv/bin/somaari-terminal --version`), Pi model and OS, what you
typed, and what ran or what you expected to be blocked.

## Supported versions

Only the latest release gets fixes.

## Scope

In scope: commands that get past the safety policy (`src/somaari_terminal/security.py`) when they
should be confirmed or blocked, secrets leaking into prompts, logs or history, and AI output that
reaches the shell without being checked. See [docs/SAFETY.md](docs/SAFETY.md) for the threat model.
