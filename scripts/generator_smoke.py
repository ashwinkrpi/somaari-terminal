#!/usr/bin/env python3
"""Live generator smoke test: a few real requests → provider / model / latency / proposal.

Needs OPENROUTER_API_KEY and/or ANTHROPIC_API_KEY (environment or .env); a provider without a
key is skipped. Makes about 10 requests. Nothing is ever executed: each proposal is only
checked with security.validate(origin="ai") and the verdict printed. Never run by the tests.

    .venv/bin/python scripts/generator_smoke.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from somaari_terminal import security
from somaari_terminal.ai.generator import Generator, GeneratorError, build_provider, provider_chain
from somaari_terminal.config import get_config
from somaari_terminal.context import build_generator_context
from somaari_terminal.envfile import load_api_keys
from somaari_terminal.session import Session

REQUESTS = [
    "what's using the most memory?",
    "show disk usage",
    "delete all temp files",
    "show me the python files here",
]
QUESTION = "In two sentences: what is a symlink?"


def short(text: str, width: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def main() -> int:
    loaded = load_api_keys()
    cfg = get_config()
    session = Session.create(cwd=Path.home())
    sec_ctx = security.SecurityContext.create(session.cwd, session.env, cfg.security)
    print(f"keys loaded from .env: {', '.join(loaded) or 'none'}")

    names = provider_chain(cfg)
    usable = []
    for name in names:
        ok, reason = build_provider(name, cfg).available()
        print(f"{name:<11} {'ok' if ok else 'skipped: ' + reason}")
        if ok:
            usable.append(name)
    if not usable:
        print("no provider has a key — nothing to do")
        return 1

    # Each provider on its own, then the full chain (which is what the app uses).
    runs = []
    for name in usable:
        only = cfg.model_copy(
            update={"generator": cfg.generator.model_copy(update={"providers": [name]})}
        )
        runs.append((name, Generator(only, providers={name: build_provider(name, only)})))
    runs.append(("chain", Generator(cfg)))
    print()
    print(f"{'via':<11} {'request':<32} {'answered by':<45} {'ms':>6}  verdict  proposal")
    for label, generator in runs:
        for request in REQUESTS:
            ctx = build_generator_context(request, session.cwd, cfg)
            started = time.monotonic()
            try:
                p = generator.generate_command(ctx)
            except GeneratorError as e:
                ms = round((time.monotonic() - started) * 1000)
                row = f"{label:<11} {short(request, 32):<32} {'-':<45} {ms:>6}"
                print(f"{row}  -        {e.message}")
                continue
            if p.cannot:
                verdict, shown = "-", p.explanation
            else:
                verdict = security.validate(p.command, "ai", sec_ctx).verdict.value
                shown = f"{p.command}  — {p.explanation}"
            by = f"{p.provider} · {p.model}"
            tries = len(p.attempts)
            if tries > 1:
                by += f" ({tries} tries)"
            print(
                f"{label:<11} {short(request, 32):<32} {short(by, 45):<45} {p.latency_ms:>6}  "
                f"{verdict:<8} {short(shown, 70)}"
            )
        generator.close()

    print()
    print(f"ask_ai via chain: {QUESTION}")
    generator = Generator(cfg)
    started = time.monotonic()
    first_ms = None
    try:
        for event in generator.answer(QUESTION):
            if event.kind == "header":
                first_ms = round((time.monotonic() - started) * 1000)
                print(f"[AI via {event.provider} · {event.model}] (first text after {first_ms} ms)")
            else:
                print(event.text, end="", flush=True)
        print(f"\n(total {round((time.monotonic() - started) * 1000)} ms)")
    except GeneratorError as e:
        print(e.message)
    finally:
        generator.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
