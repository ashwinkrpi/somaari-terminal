#!/usr/bin/env bash
# Launch somaari-terminal from this checkout's venv. Works from any directory, the XFCE menu or SSH
# (no display: a prompt in the terminal, same as `--cli`; `DISPLAY=:0 ./run.sh`: the window on the
# Pi's desktop). Arguments are passed through, e.g. `./run.sh --check`.
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd -P)"
VENV="$REPO_DIR/.venv"

if [[ ! -x "$VENV/bin/python" ]]; then
    echo "somaari-terminal: no venv at $VENV; run $REPO_DIR/install.sh first." >&2
    exit 1
fi

# shellcheck source=/dev/null
source "$VENV/bin/activate"
# .env is not sourced here: the app loads only TYPESAFE/ANTHROPIC/OPENROUTER keys from it
# (envfile.py, python-dotenv), so nothing else in .env reaches the commands you run and the
# file is never executed as shell code. See docs/DECISIONS.md.
exec python -m somaari_terminal "$@"
