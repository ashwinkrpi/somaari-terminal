# somaari-ai

Smart terminal for Raspberry Pi 5 (PySide6, X11). See `docs/BUILD-PLAN.md` and `docs/ARCHITECTURE.md`.

Dev setup (until `install.sh` exists in Stage 11):

```sh
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m somaari_ai --check
QT_QPA_PLATFORM=offscreen .venv/bin/pytest
```
