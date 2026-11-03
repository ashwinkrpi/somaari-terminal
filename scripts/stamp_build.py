#!/usr/bin/env python3
"""Stamp the build commit and date for the About section (run by install.sh).

    scripts/stamp_build.py [REPO]

Writes src/somaari_terminal/_build_info.json (git-ignored): {"version", "commit", "date"}. The app
ignores a stamp whose version differs from __version__, so a `git pull` without re-running
install.sh shows "dev" rather than an old commit. Outside a git checkout the stamp is removed
(About then shows the "dev"/"unknown" fallbacks). Standard library only; never fails the install.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = Path("src") / "somaari_terminal"


def stamp(root: Path) -> str:
    """Write (or remove) the stamp; a one-line summary."""
    package = root / PACKAGE
    target = package / "_build_info.json"
    m = re.search(
        r'^__version__ = "([^"]+)"$', (package / "__init__.py").read_text(encoding="utf-8"), re.M
    )
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],  # noqa: S607
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        commit = ""
    if not m or not re.fullmatch(r"[0-9a-f]{4,12}", commit):
        target.unlink(missing_ok=True)
        return "build info: not a git checkout; About shows build dev"
    data = {
        "version": m.group(1),
        "commit": commit,
        "date": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d"),
    }
    fd, tmp = tempfile.mkstemp(dir=package, prefix=".build_info.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.write("\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)
    return f"build info: {data['version']} {commit} {data['date']}"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else Path(__file__).resolve().parents[1]
    try:
        print(stamp(root))
    except OSError as e:
        print(f"build info: not written ({e.strerror})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
