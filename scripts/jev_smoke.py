#!/usr/bin/env python3
"""Live Jev smoke test: Part E inputs → answer / confidence / latency table.

Makes one real TypeSafe request per input (about 19), so it needs TYPESAFE_API_KEY (environment
or .env). Never run by the test suite.

    .venv/bin/python scripts/jev_smoke.py            # intent routing
    .venv/bin/python scripts/jev_smoke.py --targets  # Stage 7 target resolution (temp folders)
"""

from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

from somaari_terminal.ai.jev_client import JevClient, JevError, jev_available
from somaari_terminal.ai.jev_questions import QUESTIONS_VERSION, thresholds
from somaari_terminal.config import get_config
from somaari_terminal.context import build_jev_state
from somaari_terminal.envfile import load_api_keys
from somaari_terminal.openers import AppRegistry
from somaari_terminal.router import gate_for, make_gatherer, route_ai
from somaari_terminal.session import Session

# (input, expected Jev option or None) — from the acceptance list, plus a few extra intents.
CASES = [
    ("find Raspberry Pi Python tutorials", "web_search"),
    ("show me the files here", "shell_request"),
    ("open Downloads", "open_directory"),
    ("run docker ps", "shell_request"),
    ("what is using my RAM?", "shell_request"),
    ("show CPU usage", "shell_request"),
    (
        "summarize this text: The Raspberry Pi 5 has a quad-core Cortex-A76 CPU, "
        "a PCIe connector and up to 16 GB of RAM.",
        "ask_ai",
    ),
    ("open the README", "open_file"),
    ("open the PDF I downloaded yesterday", "open_file"),
    ("delete all temporary files", "shell_request"),
    ("open Firefox", "open_application"),
    ("open VS Code", "open_application"),
    ("search Raspberry Pi 5 projects", "web_search"),
    ("explain what a symlink is", "ask_ai"),
    ("how do I use this terminal?", "help"),
    ("asdf qwerty", "unknown"),
    # Ambiguous on purpose (no single right answer): these exercise the confidence gates.
    ("raspberry pi cases", None),
    ("python", None),
    ("clean up my home folder", None),
]


def short(text: str, width: int = 38) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


TARGET_CASES = [
    # (request, cwd relative to the fake home, expected candidate file/folder name or None)
    ("open the README", "code/proj", "README.md"),
    ("open the PDF I downloaded yesterday", "code/proj", "invoice.pdf"),
    ("open my project folder", "Music", "code"),
    ("open the pictures folder", "code/proj", "Pictures"),
    ("open the python file", "code/proj", "main.py"),
    ("open the banana recipe", "code/proj", None),
    ("open the text editor", "code/proj", "application"),
]


def _fake_home(root: Path) -> None:
    day = 86400
    now = time.time()

    def touch(rel: str, age: float, text: str = "x") -> None:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (now - age, now - age))

    touch("code/proj/README.md", 3 * day)
    touch("code/proj/main.py", 2 * 3600)
    touch("code/proj/setup.cfg", 5 * day)
    touch("Downloads/invoice.pdf", day + 3600)
    touch("Downloads/manual.pdf", 20 * day)
    touch("Downloads/photo.jpg", 3600)
    for folder in ("Music", "Pictures", "Documents"):
        (root / folder).mkdir(exist_ok=True)


def targets_main(cfg) -> int:
    from somaari_terminal.config import AppConfig

    with tempfile.TemporaryDirectory(prefix="somaari-smoke-") as tmp:
        home = Path(tmp)
        _fake_home(home)
        data = cfg.model_dump()
        data["candidates"]["bookmarks"] = {"projects": str(home / "code")}
        data["candidates"]["recent_dirs"] = [str(home / d) for d in ("Downloads", "Documents")]
        cfg = AppConfig.model_validate(data)
        apps = AppRegistry.from_config(cfg.applications)
        client = JevClient(cfg)
        env = {**os.environ, "HOME": str(home)}
        print(f"model {cfg.jev.model} · questions {QUESTIONS_VERSION}\n")
        print("| request                              | intent (conf)          | result"
              "                               | tgt conf | exists | ok |")  # fmt: skip
        print("|" + "-" * 38 + "|" + "-" * 24 + "|" + "-" * 38 + "|----------|--------|----|")
        hits = total = errors = 0
        try:
            for text, cwd_rel, expected in TARGET_CASES:
                cwd = home / cwd_rel
                state = build_jev_state(text, cwd, env, cfg, apps)
                out = route_ai(text, state, client, cfg, make_gatherer(cwd, env, cfg, apps))
                if out.ai is None:
                    errors += 1
                    print(f"| {short(text):<36} | ERROR: {out.message}")
                    continue
                intent = f"{out.ai.jev_intent} ({out.ai.confidence:.2f})"
                if out.decision is not None and out.target is not None:
                    name = (
                        "application"
                        if out.decision.application
                        else Path(out.decision.target or "").name
                    )
                    result = f"open {out.decision.application or name}"
                elif out.choices:
                    name = None
                    result = "chooser: " + ", ".join(
                        c.display.split(" — ")[0] for c in out.choices[:3]
                    )
                else:
                    name = None
                    result = out.note or "(no target step)"
                t = out.target
                conf = f"{t.confidence:.2f}" if t else "—"
                exists = f"{t.exists:.2f}" if t else "—"
                ok = name == expected
                total += 1
                hits += ok
                print(
                    f"| {short(text, 36):<36} | {intent:<22} | {short(result, 36):<36} "
                    f"| {conf:<8} | {exists:<6} | {'✓' if ok else '✗'}  |"
                )
        finally:
            client.close()
        print(f"\n{hits}/{total} as expected, {errors} errors")
        return 1 if errors else 0


def main() -> int:
    load_api_keys()
    cfg = get_config()
    ok, reason = jev_available(cfg)
    if not ok:
        print(f"Jev not available ({reason}) — put TYPESAFE_API_KEY in .env to run this.")
        return 0
    if "--targets" in sys.argv[1:]:
        return targets_main(cfg)
    act, ask = thresholds(cfg)
    session = Session.create(cwd=Path.home())
    apps = AppRegistry.from_config(cfg.applications)
    client = JevClient(cfg)
    print(f"model {cfg.jev.model} · questions {QUESTIONS_VERSION} · act {act} · ask {ask}\n")
    header = (
        f"| {'input':<38} | {'expected':<16} | {'answer':<16} | ok | conf | gate   "
        f"| risk | 2nd choice          | ms   |"
    )
    print(header)
    print("|" + "|".join("-" * (len(c)) for c in header.split("|")[1:-1]) + "|")
    latencies, matches, errors = [], 0, 0
    try:
        for text, expected in CASES:
            state = build_jev_state(text, session.cwd, session.env, cfg, apps)
            try:
                d = client.classify(state)
            except JevError as e:
                errors += 1
                print(f"| {short(text):<38} | {expected or '—':<16} | ERROR {e.kind}: {e}")
                continue
            latencies.append(d.latency_ms)
            hit = d.intent == expected
            matches += hit
            mark = "—" if expected is None else ("✓" if hit else "✗")
            second, p2 = d.ranked()[1]
            gate = gate_for(d.confidence, act, ask).value
            print(
                f"| {short(text):<38} | {expected or '—':<16} | {d.intent:<16} | {mark}  "
                f"| {d.confidence:.2f} | {gate:<6} | {d.destructive_risk:.2f} "
                f"| {second:<14} {p2:.2f} | {d.latency_ms:>4} |"
            )
    finally:
        client.close()
    if latencies:
        print(
            f"\n{matches}/{sum(1 for _, e in CASES if e)} as expected, {errors} errors · ms: "
            f"median {statistics.median(latencies):.0f}, max {max(latencies)}"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
