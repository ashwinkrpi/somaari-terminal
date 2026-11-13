#!/usr/bin/env bash
# Install somaari-terminal for the current user: venv, config/data dirs, .env, XFCE menu entry and
# the ~/.local/bin/somaari-terminal command.
# Idempotent: safe to re-run after `git pull`. Never uses sudo; never overwrites your config or .env.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: ./install.sh [--dev] [--skip-pip] [--slim]

  --dev        also install test/lint tools (pytest, pytest-qt, ruff)
  --skip-pip   reuse the packages already in .venv (re-runs only the setup steps)
  --slim       remove the ~150 MB of PySide6 the app never loads (Designer, QML, tools);
               remembered, so later runs re-apply it after pip
EOF
}

DEV=0
SKIP_PIP=0
SLIM=0
for arg in "$@"; do
    case "$arg" in
        --dev) DEV=1 ;;
        --skip-pip) SKIP_PIP=1 ;;
        --slim) SLIM=1 ;;
        -h | --help) usage; exit 0 ;;
        *) echo "install.sh: unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
APP=somaari-terminal
LEGACY_APP=somaari-ai
VENV="$REPO_DIR/.venv"
: "${HOME:?HOME is not set}"
# Same locations platformdirs uses on Linux (config.app_paths), so the app finds them.
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/$APP"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/$APP"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP_FILE="$APPS_DIR/$APP.desktop"
RUN_SH="$REPO_DIR/run.sh"
ICON="$REPO_DIR/assets/$APP.svg"

NOTES=()
note() { NOTES+=("$1"); }
step() { printf '==> %s\n' "$1"; }
die() { printf 'install.sh: %s\n' "$1" >&2; exit 1; }

# --- Required commands -------------------------------------------------------------------
step "Checking required commands"
for cmd in bash xdg-open; do
    command -v "$cmd" >/dev/null 2>&1 || die "'$cmd' is required but not installed (apt: ${cmd/xdg-open/xdg-utils})."
done

# --- Python >= 3.11 ----------------------------------------------------------------------
python_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; }

PYTHON=""
for candidate in "${PYTHON_BIN:-}" python3.13 python3.12 python3.11 python3; do
    [[ -n "$candidate" ]] || continue
    if command -v "$candidate" >/dev/null 2>&1 && python_ok "$candidate"; then
        PYTHON="$(command -v "$candidate")"
        break
    fi
done
[[ -n "$PYTHON" ]] || die "Python 3.11 or newer is required (found: $(python3 --version 2>&1 || echo none))."
step "Using $("$PYTHON" --version) ($PYTHON)"

# --- Virtual environment -----------------------------------------------------------------
if [[ -x "$VENV/bin/python" ]] && python_ok "$VENV/bin/python"; then
    step "Reusing $VENV"
else
    [[ ! -e "$VENV" ]] || die "$VENV exists but is broken or too old; remove it and re-run."
    step "Creating $VENV"
    "$PYTHON" -m venv "$VENV" ||
        die "could not create the venv; install the venv module (apt: python3-venv) and re-run."
fi

if [[ "$SKIP_PIP" == 1 ]]; then
    step "Skipping pip (--skip-pip)"
    "$VENV/bin/python" -c 'import somaari_terminal' 2>/dev/null ||
        die "--skip-pip: somaari_terminal is not installed in $VENV; run without --skip-pip."
else
    # Editable install: config/default.yaml and prompts/ are read from this checkout.
    target="."
    [[ "$DEV" == 1 ]] && target=".[dev]"
    step "Installing somaari-terminal into the venv (pip install -e \"$target\")"
    (cd "$REPO_DIR" && "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -e "$target")

    # Packages older versions installed that the app no longer uses (pip never removes them).
    # Each goes only if nothing installed still requires it; the order lets dependencies follow.
    for pkg in anthropic jiter docstring-parser sniffio; do
        info="$("$VENV/bin/python" -m pip show "$pkg" 2>/dev/null)" || continue
        if grep -q '^Required-by: *$' <<<"$info"; then
            step "Removing $pkg (no longer used)"
            "$VENV/bin/python" -m pip uninstall --quiet --yes "$pkg"
        fi
    done
fi

# --- Slim PySide6 (opt-in) ---------------------------------------------------------------
# The marker makes it stick: a pip upgrade of PySide6 brings the files back, so every later run
# that runs pip removes them again. scripts/slim_qt.py puts everything back if Qt would no
# longer start.
SLIM_MARKER="$VENV/.somaari-slim"
[[ "$SLIM" == 1 ]] && touch "$SLIM_MARKER"
if [[ "$SLIM" == 1 || (-e "$SLIM_MARKER" && "$SKIP_PIP" == 0) ]]; then
    step "Removing unused PySide6 files (--slim)"
    "$VENV/bin/python" "$REPO_DIR/scripts/slim_qt.py" ||
        note "PySide6 was left as installed (see the slim_qt message above)"
fi

# --- Build info (About: commit and date) -------------------------------------------------
if [[ -f "$REPO_DIR/scripts/stamp_build.py" && -d "$REPO_DIR/src/somaari_terminal" ]]; then
    step "Stamping build info"
    "$VENV/bin/python" "$REPO_DIR/scripts/stamp_build.py" "$REPO_DIR" ||
        note "Could not stamp build info (About shows build dev)"
fi

# --- Config and data dirs ----------------------------------------------------------------
# Before mkdir below, or the app's own move on first start (config.migrate_legacy_dirs) would see
# a new folder already there and leave the old one behind.
move_legacy_dir() {
    local old="$1" new="$2"
    [[ -d "$old" ]] || return 0
    if [[ -e "$new" ]]; then
        note "both $old and $new exist: using the new one, the old one is not merged"
    else
        mv -- "$old" "$new"
        echo "  moved $old to $new"
    fi
}
step "Moving folders from the old name ($LEGACY_APP), if any"
mkdir -p "$(dirname -- "$CONFIG_DIR")" "$(dirname -- "$DATA_DIR")"
move_legacy_dir "$(dirname -- "$CONFIG_DIR")/$LEGACY_APP" "$CONFIG_DIR"
move_legacy_dir "$(dirname -- "$DATA_DIR")/$LEGACY_APP" "$DATA_DIR"

step "Creating $CONFIG_DIR and $DATA_DIR"
mkdir -p "$CONFIG_DIR" "$DATA_DIR/logs" "$DATA_DIR/history"

USER_CONFIG="$CONFIG_DIR/config.yaml"
if [[ -e "$USER_CONFIG" ]]; then
    note "Kept your existing $USER_CONFIG"
else
    # A commented-out copy: shows every option without pinning today's defaults (lists such as
    # the security rules replace rather than merge, so a live copy would freeze them).
    {
        echo "# somaari-terminal user settings. Uncomment and change only what you need; everything else"
        echo "# comes from $REPO_DIR/config/default.yaml and follows updates."
        echo "# The settings dialog rewrites this file; comments here are not kept."
        echo "#"
        sed -e 's/^/# /' -e 's/^# $/#/' "$REPO_DIR/config/default.yaml"
    } >"$USER_CONFIG"
    note "Created $USER_CONFIG (all options commented out)"
fi

# --- .env (API keys) ---------------------------------------------------------------------
ENV_FILE="$REPO_DIR/.env"
if [[ -e "$ENV_FILE" ]]; then
    perms="$(stat -c '%a' "$ENV_FILE")"
    if [[ "$perms" != 600 ]]; then
        note "WARNING: $ENV_FILE is mode $perms; restrict it with: chmod 600 \"$ENV_FILE\""
    fi
else
    (umask 077 && cp "$REPO_DIR/.env.example" "$ENV_FILE")
    chmod 600 "$ENV_FILE"
    note "Created $ENV_FILE from .env.example (mode 600) — add your keys there"
fi

# Names only, never values. The app reads the repo .env, then $CONFIG_DIR/.env.
missing_keys="$(
    "$VENV/bin/python" - "$ENV_FILE" "$CONFIG_DIR/.env" <<'PY'
import sys
from pathlib import Path

from somaari_terminal.envfile import missing_api_keys

print(" ".join(missing_api_keys(Path(p) for p in sys.argv[1:])))
PY
)"

# --- Optional commands -------------------------------------------------------------------
FOUND=()
NOT_FOUND=()
for cmd in xfce4-terminal thunar brave-browser chromium chromium-browser firefox firefox-esr code ollama; do
    if command -v "$cmd" >/dev/null 2>&1; then FOUND+=("$cmd"); else NOT_FOUND+=("$cmd"); fi
done

# --- Menu entry --------------------------------------------------------------------------
# Desktop Entry spec: quote Exec only when needed, escaping ", `, $ and \ inside the quotes.
desktop_exec() {
    local p="$1" b="\\"
    if [[ "$p" =~ ^[A-Za-z0-9_./+,@:-]+$ ]]; then
        printf '%s' "$p"
        return
    fi
    # Exec quoting escapes " ` $ \ with a backslash; the file format then doubles every
    # backslash (so \ becomes \\\\ and " becomes \\"). A literal % is written %%.
    p="${p//"$b"/"$b$b$b$b"}"
    p="${p//'"'/"$b$b"'"'}"
    p="${p//'`'/"$b$b"'`'}"
    p="${p//'$'/"$b$b"'$'}"
    p="${p//%/%%}"
    printf '"%s"' "$p"
}

step "Writing $DESKTOP_FILE"
mkdir -p "$APPS_DIR"
tmp_desktop="$(mktemp "$APPS_DIR/.$APP.XXXXXX")"
cat >"$tmp_desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=somaari-terminal
GenericName=Smart Terminal
Comment=Terminal that understands commands, paths, URLs and plain English
Exec=$(desktop_exec "$RUN_SH")
Icon=$ICON
Terminal=false
Categories=System;Utility;TerminalEmulator;
Keywords=terminal;shell;ai;assistant;
StartupNotify=true
StartupWMClass=$APP
X-Somaari-Terminal-Installer=install.sh
EOF
chmod 644 "$tmp_desktop"
mv -f "$tmp_desktop" "$DESKTOP_FILE"

# The menu entry from before the rename, only if our installer wrote it.
LEGACY_DESKTOP_FILE="$APPS_DIR/$LEGACY_APP.desktop"
if [[ -f "$LEGACY_DESKTOP_FILE" ]] && grep -qx 'X-Somaari-AI-Installer=install.sh' "$LEGACY_DESKTOP_FILE"; then
    rm -f -- "$LEGACY_DESKTOP_FILE"
fi

if command -v desktop-file-validate >/dev/null 2>&1; then
    # Hints are dropped: the spec'd System;Utility; pair always triggers a "two main categories" one.
    validation="$(desktop-file-validate "$DESKTOP_FILE" 2>&1 | grep -v ': hint: ' || true)"
    [[ -z "$validation" ]] || note "desktop-file-validate: ${validation//$'\n'/; }"
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || note "update-desktop-database failed (menu may refresh on next login)"
fi

# --- Command on PATH ---------------------------------------------------------------------
# ~/.local/bin/somaari-terminal -> run.sh, so `somaari-terminal` and `somaari-terminal --cli`
# work from any shell without activating the venv. Only a free path or a link to a run.sh
# (ours, or an older checkout's) is (re)written; anything else there is left alone.
BIN_DIR="$HOME/.local/bin"
BIN_LINK="$BIN_DIR/$APP"
COMMAND_DESC="$RUN_SH"
if [[ -L "$BIN_LINK" && "$(basename -- "$(readlink -- "$BIN_LINK")")" == run.sh ]] || [[ ! -e "$BIN_LINK" && ! -L "$BIN_LINK" ]]; then
    step "Linking $BIN_LINK to $RUN_SH"
    mkdir -p "$BIN_DIR"
    ln -sfn -- "$RUN_SH" "$BIN_LINK"
    COMMAND_DESC="$APP   (or $APP --cli for the prompt)"
    case ":${PATH:-}:" in
        *":$BIN_DIR:"*) ;;
        *) note "$BIN_DIR is not on your PATH yet: log out and in again (Debian's ~/.profile adds it when it exists), or use $RUN_SH" ;;
    esac
else
    note "Left $BIN_LINK alone: it is not a link to run.sh; start the app with $RUN_SH"
fi

# --- Summary -----------------------------------------------------------------------------
echo
echo "somaari-terminal installed."
echo "  command    : $COMMAND_DESC"
echo "  run        : $RUN_SH   (from SSH: a prompt in the terminal; DISPLAY=:0 $RUN_SH opens the window)"
echo "  menu entry : $DESKTOP_FILE"
echo "  config     : $USER_CONFIG"
echo "  data/logs  : $DATA_DIR"
echo "  API keys   : $ENV_FILE"
if [[ -n "$missing_keys" ]]; then
    echo "  keys empty : $missing_keys"
    echo "               (the app still works: TYPESAFE = AI routing, OPENROUTER/ANTHROPIC = AI commands)"
else
    echo "  keys empty : none"
fi
echo "  found      : ${FOUND[*]:-none}"
echo "  not found  : ${NOT_FOUND[*]:-none} (optional)"
for n in "${NOTES[@]}"; do
    echo "  - $n"
done
