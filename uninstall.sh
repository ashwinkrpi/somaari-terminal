#!/usr/bin/env bash
# Remove the somaari-ai menu entry and, after asking, its config and data dirs.
# Never touches this checkout (.venv, .env, source) or anything else. No sudo.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: ./uninstall.sh [--yes | --keep-data]

  (no option)   remove the menu entry, then ask before removing config and data
  --yes         also remove config and data without asking
  --keep-data   remove only the menu entry
EOF
}

ANSWER=""
for arg in "$@"; do
    case "$arg" in
        --yes) ANSWER=y ;;
        --keep-data) ANSWER=n ;;
        -h | --help) usage; exit 0 ;;
        *) echo "uninstall.sh: unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

APP=somaari-ai
: "${HOME:?HOME is not set}"
# Same locations as install.sh / platformdirs.
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/$APP"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/$APP"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP_FILE="$APPS_DIR/$APP.desktop"

if [[ -f "$DESKTOP_FILE" ]]; then
    if grep -qx 'X-Somaari-AI-Installer=install.sh' "$DESKTOP_FILE"; then
        rm -f -- "$DESKTOP_FILE"
        echo "Removed $DESKTOP_FILE"
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
        fi
    else
        echo "Left $DESKTOP_FILE alone: it was not written by install.sh"
    fi
else
    echo "No menu entry at $DESKTOP_FILE"
fi

# ask <question>: y/N; defaults to N when there is no terminal to ask on.
ask() {
    if [[ -n "$ANSWER" ]]; then
        [[ "$ANSWER" == y ]]
        return
    fi
    if [[ ! -t 0 ]]; then
        return 1
    fi
    local reply
    read -r -p "$1 [y/N] " reply
    [[ "$reply" == [yY] || "$reply" == [yY][eE][sS] ]]
}

remove_dir() {
    local dir="$1" what="$2"
    # Guard: only ever a directory named somaari-ai.
    [[ "$(basename -- "$dir")" == "$APP" ]] || return 0
    if [[ ! -d "$dir" ]]; then
        echo "No $what at $dir"
    elif ask "Remove $what at $dir?"; then
        rm -rf -- "$dir"
        echo "Removed $dir"
    else
        echo "Kept $dir"
    fi
}

extra=""
[[ -f "$CONFIG_DIR/.env" ]] && extra=" (includes a .env with API keys)"
remove_dir "$CONFIG_DIR" "config$extra"
remove_dir "$DATA_DIR" "data (history, logs)"

echo "The checkout, its .venv and .env are untouched; delete the folder to remove them."
