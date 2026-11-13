#!/usr/bin/env bash
# Remove the somaari-terminal menu entry and command and, after asking, its config and data dirs.
# Never touches this checkout (.venv, .env, source) or anything else. No sudo.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: ./uninstall.sh [--yes | --keep-data]

  (no option)   remove the menu entry and command, then ask before removing config and data
  --yes         also remove config and data without asking
  --keep-data   remove only the menu entry and the ~/.local/bin/somaari-terminal command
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

APP=somaari-terminal
: "${HOME:?HOME is not set}"
# Same locations as install.sh / platformdirs.
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/$APP"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/$APP"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP_FILE="$APPS_DIR/$APP.desktop"

# The new entry and, if it is still there, the one from before the rename (somaari-ai).
remove_desktop_file() {
    local file="$1"
    if [[ -f "$file" ]]; then
        if grep -qxE 'X-Somaari-(Terminal|AI)-Installer=install.sh' "$file"; then
            rm -f -- "$file"
            echo "Removed $file"
            if command -v update-desktop-database >/dev/null 2>&1; then
                update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
            fi
        else
            echo "Left $file alone: it was not written by install.sh"
        fi
    else
        echo "No menu entry at $file"
    fi
}
remove_desktop_file "$DESKTOP_FILE"
[[ ! -f "$APPS_DIR/somaari-ai.desktop" ]] || remove_desktop_file "$APPS_DIR/somaari-ai.desktop"

# The ~/.local/bin command install.sh made: only a link to this checkout's run.sh.
REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
BIN_LINK="$HOME/.local/bin/$APP"
if [[ -L "$BIN_LINK" && "$(readlink -- "$BIN_LINK")" == "$REPO_DIR/run.sh" ]]; then
    rm -f -- "$BIN_LINK"
    echo "Removed $BIN_LINK"
elif [[ -e "$BIN_LINK" || -L "$BIN_LINK" ]]; then
    echo "Left $BIN_LINK alone: it does not point to $REPO_DIR/run.sh"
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
    # Guard: only ever a directory named somaari-terminal.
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
