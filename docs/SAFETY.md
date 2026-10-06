# Safety

somaari-ai runs shell commands, some of them suggested by AI. This page says what can go wrong,
what the app does about it, and what leaves your machine. The rules themselves live in
[`src/somaari_ai/security.py`](../src/somaari_ai/security.py) and
[`config/default.yaml`](../config/default.yaml) (`security:` section).

## Threat model
- **Wrong or harmful AI suggestions:** a model proposes a destructive or surprising command.
- **Prompt injection:** text in command output or file names tries to steer the AI.
- **Leaked secrets:** API keys or tokens end up in prompts, logs or history.
- **Out of scope:** a compromised user account, malicious local config, or you typing a
  destructive command yourself and approving it.

## What the policy does
Every command, typed or AI-generated, goes through `security.validate()` and gets
**allow**, **confirm** or **block**.
- **Block:** hard-coded dangerous patterns (recursive `rm`/`chmod`/`chown` on system or home
  paths, `mkfs`, raw disk or `/boot` writes, fork bombs, `curl … | sh`), plus AI commands that
  can't be parsed or whose command name is computed at run time. Config can only add blocks.
- **Confirm:** `sudo`/`su` and the `security.user_confirm` list for typed commands; for AI
  commands, anything not entirely on the `security.ai_readonly` list.
- No AI field can lower a verdict. Jev only picks from options the app supplies; it never writes
  commands or paths.

## Data leaving the device
- **TypeSafe (Jev):** input the app can't place locally, plus small context (OS, folder name,
  candidate descriptions for `open …`).
- **OpenRouter, then Anthropic:** plain-English requests for the command generator, secrets
  masked. OpenRouter's free models may log prompts.
- Nothing is sent without a key, and `privacy.allow_cloud: false` stops all cloud calls. Full
  details: [README → Privacy](../README.md#-privacy).

## Keys
API keys go only in `.env` (see `.env.example`). They are never passed to commands you run,
never logged, and masked in history. No warranty: review AI-suggested commands before running.
