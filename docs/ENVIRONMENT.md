# Environment — reference machine

Reference machine: Raspberry Pi 5, 8 GB, Debian 12 (bookworm) / Twister OS, X11 (XFCE).
Inspected 2026-09-27 at Stage 0. Snapshot only; re-check if the OS is upgraded.

## System

| Item | Value |
|---|---|
| Python | 3.11.2 |
| Kernel | Linux 6.12 (rpt-rpi-v8), aarch64 |
| OS | Debian GNU/Linux 12 (bookworm), Twister OS base |
| glibc | 2.36 |
| CPU / RAM | 4 cores / 8 GB (memory is shared with other services, so keep the app lean) |

## Desktop session

| Variable | Value |
|---|---|
| XDG_CURRENT_DESKTOP | XFCE |
| XDG_SESSION_TYPE | **x11** (no WAYLAND_DISPLAY) |

## Tools the app relies on

- `bash`, `xdg-open`, `xdg-mime`, `git`, `curl`; a terminal (`xfce4-terminal`) and file manager
  (`thunar`) for hand-offs. Browser and other apps are whatever the user has installed; the app
  goes through `xdg-open` and config, never a hard-coded app.

## Relevant apt packages

Needed by Qt ≥ 6.5's xcb plugin: libxcb-cursor0, libegl1, libgl1, libxkbcommon0.

## PySide6 test (throwaway venv in /tmp, removed afterwards)

- `pip install PySide6` → **worked**, 31 s (fresh venv, pip upgraded first).
- Resolved: PySide6 **6.8.0.2** (Qt 6.8.0), wheels `cp39-abi3-manylinux_2_31_aarch64`
  (PySide6_Essentials 92 MB, PySide6_Addons 129 MB). Venv size ~589 MB.
- Newer PySide6 releases are not offered on this Pi: `pip index versions` tops out at 6.8.0.2, i.e.
  later aarch64 wheels need a newer glibc than bookworm's 2.36.
- Offscreen smoke test (`QT_QPA_PLATFORM=offscreen`, QApplication + QPlainTextEdit, quit via
  QTimer): exit 0, platform `offscreen`, start-up 0.18–0.25 s, max RSS ~48 MB.
- xcb platform plugin (`libqxcb.so`) is present in the wheel for the real X11 session.
- GTK4 fallback was not needed and was not tested.

## Ollama

- Optional and off by default. The app detects a running server; it never starts it or pulls models.

## TypeSafe / Jev

- `TYPESAFE_API_KEY`: **not set**.
- TypeSafe Claude Code skill: **available** (`typesafe:typesafe-ai`).

## Recommendations

**GUI toolkit: PySide6** — keep the stack in ARCHITECTURE.md unchanged.
- Depend on `PySide6-Essentials` rather than the `PySide6` meta-package: it has QtWidgets/QtCore/QtGui,
  and skips ~129 MB of Addons we don't need. (Record in DECISIONS.md at Stage 1.)
- Pin `<6.9` for now (e.g. `PySide6-Essentials>=6.8,<6.9`) so installs don't fail if a manylinux_2_31
  wheel is ever missing; revisit if the OS moves to Debian 13.

**Defaults**
- Browser: open URLs with `xdg-open` (the user's default). Config holds a fallback list.
- Terminal for interactive/full-screen handoff: `xfce4-terminal`.
- File manager: `thunar`, reached via `xdg-open` for directories; files open in their MIME default
  (e.g. PDF → the desktop's PDF viewer).
- Shell for the PTY executor: `bash` (predictable for AI-generated commands), even though the
  login shell may differ. Make it configurable.
- AI generator (decided after this inspection, see ARCHITECTURE.md): Claude API → OpenRouter.
  Later reversed: OpenRouter `openrouter/free` is tried first, Claude is the fallback.
  Ollama stays optional/off; if enabled, prefer a small (≤3B) model.

**Risks**
- Memory pressure: other services may share the Pi's RAM. A 3B Ollama model (~2–3 GB) can push
  into swap. Keep Ollama optional, prefer the smallest model that
  works, and keep the app itself lean (48 MB baseline for Qt; lazy-import the rest).
- Ollama is off by default. The app must show "Ollama not running", not try to start it.
- `TYPESAFE_API_KEY` is unset. Needed from Stage 6; until then everything must work deterministically.
- PySide6 is capped at 6.8.x by glibc 2.36 (see above).
- X11 session: Wayland-specific code isn't needed. `DISPLAY=:0` is needed when running from SSH.
