# Environment — Stage 0 inspection

Inspected 2026-09-27 on the dev Pi. Snapshot only; re-check if the OS is upgraded.

## System

| Item | Value |
|---|---|
| `python3 --version` | Python 3.11.2 |
| `uname -a` | Linux raspberrypi5 6.12.96+rpt-rpi-v8 #1 SMP PREEMPT Debian 1:6.12.96-1+rpt1 (2026-07-24) aarch64 GNU/Linux |
| `/etc/os-release` | Debian GNU/Linux 12 (bookworm), VERSION_ID=12 (Twister OS base) |
| glibc | 2.36 |
| `nproc` | 4 |
| `free -h` | Mem 7.8Gi total, 5.4Gi used, 517Mi free, 2.4Gi available · Swap 8.0Gi, 1.7Gi used |
| `df -h ~` | /dev/nvme0n1p2 235G, 138G used, 92G avail (61%) |
| Login shell | /usr/bin/zsh |

## Desktop session

| Variable | Value |
|---|---|
| XDG_CURRENT_DESKTOP | XFCE |
| DESKTOP_SESSION | lightdm-xsession |
| XDG_SESSION_TYPE | **x11** (no WAYLAND_DISPLAY) |
| DISPLAY | :0.0 |

## Tools (`command -v`)

| Tool | Path |
|---|---|
| bash | /usr/bin/bash |
| zsh | /usr/bin/zsh |
| xdg-open | /usr/bin/xdg-open |
| xdg-mime | /usr/bin/xdg-mime |
| thunar | /usr/bin/thunar |
| xfce4-terminal | /usr/bin/xfce4-terminal |
| brave-browser | /usr/bin/brave-browser |
| firefox | **missing** |
| chromium | /usr/bin/chromium |
| chromium-browser | /usr/bin/chromium-browser |
| code | /usr/bin/code |
| ollama | /usr/local/bin/ollama |
| git | /usr/bin/git |
| curl | /usr/bin/curl |

## Default handlers

- `xdg-settings get default-web-browser` → `brave-browser.desktop`
- `xdg-mime query default application/pdf` → `atril.desktop`

## Relevant apt packages

Installed: python3-venv, python3-gi (3.42.2), libxcb-cursor0 (needed by Qt ≥ 6.5 xcb plugin), libegl1, libgl1.
Not installed: gir1.2-gtk-4.0 (so GTK4 is not usable today without apt install).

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

- Binary installed; systemd service `ollama` is **inactive and disabled**;
  `curl -s localhost:11434/api/tags` → no response.
- Models on disk (`/usr/share/ollama/.ollama/models`): `llama3.2:latest`, `qwen2.5-coder:3b`,
  `nomic-embed-text:latest`, `LiquidAI/lfm2.5-1.2b-instruct:latest`.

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
- Browser: open URLs with `xdg-open` (currently Brave). Config fallback list: `brave-browser`, `chromium`.
  Don't reference firefox; it isn't installed.
- Terminal for interactive/full-screen handoff: `xfce4-terminal`.
- File manager: `thunar`, reached via `xdg-open` for directories; files open in their MIME default
  (PDF → Atril).
- Shell for the PTY executor: `bash` (predictable for AI-generated commands), even though the
  login shell is zsh. Make it configurable.
- AI generator (decided after this inspection, see ARCHITECTURE.md): Claude API → OpenRouter.
  Ollama stays optional/off; if enabled, `qwen2.5-coder:3b` or the lighter `lfm2.5-1.2b-instruct`.

**Risks**
- Memory pressure: only ~2.4 GiB available with swap already in use. A 3B Ollama model (~2–3 GB)
  will push into swap alongside n8n/Docker. Keep Ollama optional, prefer the smallest model that
  works, and keep the app itself lean (48 MB baseline for Qt; lazy-import the rest).
- Ollama is off by default. The app must show "Ollama not running", not try to start it.
- `TYPESAFE_API_KEY` is unset. Needed from Stage 6; until then everything must work deterministically.
- PySide6 is capped at 6.8.x by glibc 2.36 (see above).
- X11 session: Wayland-specific code isn't needed. `DISPLAY=:0` is needed when running from SSH.
