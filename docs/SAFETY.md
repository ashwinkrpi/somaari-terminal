# Safety

somaari-terminal runs shell commands, some of them suggested by AI. This page says what can go wrong,
what the app does about it, and what leaves your machine. The rules themselves live in
[`src/somaari_terminal/security.py`](../src/somaari_terminal/security.py) and
[`config/default.yaml`](../config/default.yaml) (`security:` section).

## Threat model
- **Wrong or harmful AI suggestions:** a model proposes a destructive or surprising command.
- **Prompt injection:** text in command output or file names tries to steer the AI.
  Note: the default AI read-only allowlist (`DEFAULT_AI_READONLY` in
  `src/somaari_terminal/patterns.py`) permits commands such as `cat`, `head`, `tail`, `grep`, and
  `find` to run without confirmation. A prompt-injected suggestion could therefore display local
  files (such as `.env` or `~/.ssh/*`) in your terminal view, though secrets matching redaction
  patterns are still masked by `redact_text()` before entering `OutputTail`, `TurnHistory`, or
  logs. If you want to restrict those paths further, add entries to `security.ai_readonly_deny` in
  your config.
- **Leaked secrets:** API keys or tokens end up in prompts, logs or history.
- **Out of scope:** a compromised user account, malicious local config, or you typing a
  destructive command yourself and approving it.

## What the policy does
Every command, typed or AI-generated, goes through `security.validate()` and gets
**allow**, **confirm** or **block**. Config can only add blocks, and no AI field can lower a
verdict. Jev only picks from options the app supplies; it never writes commands or paths.
Which commands get which verdict: [README → Security model](../README.md#%EF%B8%8F-security-model).

## Data leaving the device
- **TypeSafe (Jev):** input the app can't place locally, plus small context (OS, folder name,
  candidate descriptions for `open …`).
- **OpenRouter, then Anthropic:** plain-English requests for the command generator, secrets
  masked. OpenRouter's free models may log prompts.
- Nothing is sent without a key, and `privacy.allow_cloud: false` stops all cloud calls. Full
  details: [README → Privacy](../README.md#-privacy).

## Keys
API keys go only in `.env` (see `.env.example`). They are never passed to commands you run,
never logged, and masked in history. Where to put them:
[GUIDE → API keys](GUIDE.md#api-keys). No warranty: review AI-suggested commands before running.
