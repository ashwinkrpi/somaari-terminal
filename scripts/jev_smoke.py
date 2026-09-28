#!/usr/bin/env python3
"""Live Jev smoke test: Part E inputs → answer / confidence / latency table.

Makes one real TypeSafe request per input (about 16), so it needs TYPESAFE_API_KEY (environment
or .env). Never run by the test suite. Usage: .venv/bin/python scripts/jev_smoke.py
"""

from __future__ import annotations

import statistics
import sys
from pathlib import Path

from somaari_ai.ai.jev_client import JevClient, JevError, jev_available
from somaari_ai.ai.jev_questions import QUESTIONS_VERSION, thresholds
from somaari_ai.config import get_config
from somaari_ai.context import build_jev_state
from somaari_ai.envfile import load_api_keys
from somaari_ai.openers import AppRegistry
from somaari_ai.router import gate_for
from somaari_ai.session import Session

# (input, expected Jev option or None) — from docs/BUILD-PLAN.md Part E, plus a few extra intents.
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


def main() -> int:
    load_api_keys()
    cfg = get_config()
    ok, reason = jev_available(cfg)
    if not ok:
        print(f"Jev not available ({reason}) — put TYPESAFE_API_KEY in .env to run this.")
        return 0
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
