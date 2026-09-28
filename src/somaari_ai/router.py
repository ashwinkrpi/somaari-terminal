"""Routing: builtins → deterministic detector → Jev.

route_local() is fast and runs on the GUI thread; route_ai() blocks on the network and runs on
the worker pool. route() chains both (blocking) for scripts and tests. No GUI imports.

Jev picks one of our intent options; the router maps it to an Intent and gates on confidence
(thresholds from ai/jev_questions.py, overridable in config). In Stage 6 only web_search and
help are carried out; other intents are displayed and wait for Stages 7–8.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from somaari_ai.ai import decision_log
from somaari_ai.ai.jev_client import (
    JevBadResponse,
    JevDecision,
    JevError,
    JevUnavailable,
    jev_available,
)
from somaari_ai.ai.jev_questions import (
    DESTRUCTIVE_RISK_THRESHOLD,
    QUESTIONS_VERSION,
    thresholds,
)
from somaari_ai.builtins import BuiltinResult, run_builtin
from somaari_ai.config import AppConfig
from somaari_ai.context import build_jev_state
from somaari_ai.detector import DetectContext, detect, search_query
from somaari_ai.models import AiRoute, Gate, Intent, RouteDecision
from somaari_ai.openers import AppRegistry
from somaari_ai.session import Session

log = logging.getLogger(__name__)

# Messages from docs/BUILD-PLAN.md Part E.
UNAVAILABLE_MESSAGE = "AI routing unavailable — type a command, path or URL."
BAD_DECISION_MESSAGE = "Router error: invalid decision received."
UNSURE_MESSAGE = "I couldn't confidently work out what you want."

# Jev option label → our Intent. Keys must equal jev_questions.JEV_INTENTS (a test checks).
JEV_TO_INTENT: dict[str, Intent] = {
    "shell_request": Intent.SHELL,
    "open_file": Intent.FILE,
    "open_directory": Intent.DIRECTORY,
    "open_application": Intent.APPLICATION,
    "web_search": Intent.WEB_SEARCH,
    "ask_ai": Intent.ASK_AI,
    "help": Intent.HELP,
    "unknown": Intent.UNKNOWN,
}

# Short human labels for the chooser line.
CHOICE_LABELS: dict[str, str] = {
    "shell_request": "run a command",
    "open_file": "open a file",
    "open_directory": "open a folder",
    "open_application": "launch an app",
    "web_search": "web search",
    "ask_ai": "ask AI",
    "help": "help",
    "unknown": "none of these",
}


class OutcomeKind(StrEnum):
    BUILTIN = "builtin"  # run_builtin handled it (result in .builtin)
    DECISION = "decision"  # deterministic detector decision (in .decision)
    AI = "ai"  # Jev answered (.ai; .decision only when it can be carried out now)
    UNAVAILABLE = "unavailable"  # no key / disabled / offline / auth / rate limit
    ERROR = "error"  # Jev answered something we can't use


@dataclass(frozen=True)
class RouteOutcome:
    kind: OutcomeKind
    builtin: BuiltinResult | None = None
    decision: RouteDecision | None = None
    ai: AiRoute | None = None
    message: str = ""
    error_kind: str = ""  # JevError.kind or the jev_available() reason


class Classifier(Protocol):
    def classify(self, state: Any) -> JevDecision: ...


# --- local (GUI thread) ------------------------------------------------------------------------


def route_local(
    text: str, session: Session, history: Sequence[str], ctx: DetectContext
) -> RouteOutcome | None:
    """Builtins, then the detector. None means only Jev can tell."""
    builtin = run_builtin(text, session, history)
    if builtin is not None:
        return RouteOutcome(OutcomeKind.BUILTIN, builtin=builtin)
    decision = detect(text, ctx)
    if decision is None:
        return None
    return RouteOutcome(OutcomeKind.DECISION, decision=decision)


def unavailable(reason: str) -> RouteOutcome:
    return RouteOutcome(OutcomeKind.UNAVAILABLE, message=UNAVAILABLE_MESSAGE, error_kind=reason)


# --- Jev (worker thread) -----------------------------------------------------------------------


def gate_for(confidence: float, act: float, ask: float) -> Gate:
    if confidence >= act:
        return Gate.ACT
    if confidence >= ask:
        return Gate.CHOOSE
    return Gate.UNSURE


def to_ai_route(jev: JevDecision, act: float, ask: float) -> AiRoute:
    return AiRoute(
        jev_intent=jev.intent,
        intent=JEV_TO_INTENT[jev.intent],
        confidence=jev.confidence,
        gate=gate_for(jev.confidence, act, ask),
        destructive_risk=jev.destructive_risk,
        alternatives=jev.ranked(),
        latency_ms=jev.latency_ms,
    )


def web_query(text: str, prefixes: Sequence[str]) -> str:
    """Deterministic extractor first (`search for X` → X), else the whole text."""
    return search_query(text, prefixes) or text.strip()


def decision_for(ai: AiRoute, text: str, cfg: AppConfig) -> RouteDecision | None:
    """A RouteDecision for intents that can be carried out now, only when Jev is confident.

    shell_request and open_* stay display-only until Stages 7–8 supply a command or a real
    target; a Jev decision can never fall back to running the raw text.
    """
    if ai.gate is not Gate.ACT:
        return None
    common = {"source": "jev", "confidence": ai.confidence, "reason": f"Jev: {ai.jev_intent}"}
    if ai.intent is Intent.WEB_SEARCH:
        query = web_query(text, cfg.search.prefixes)
        return RouteDecision(intent=Intent.WEB_SEARCH, search_query=query, **common)
    if ai.intent in (Intent.HELP, Intent.ASK_AI, Intent.UNKNOWN):
        return RouteDecision(intent=ai.intent, **common)
    return None


def route_ai(text: str, state: Any, client: Classifier, cfg: AppConfig) -> RouteOutcome:
    """Ask Jev and map the answer. Blocks on the network; never raises for Jev failures."""
    act, ask = thresholds(cfg)
    try:
        jev = client.classify(state)
    except JevUnavailable as e:
        return unavailable(e.kind)
    except JevBadResponse as e:
        decision_log.record(text, questions_version=QUESTIONS_VERSION, error=e.kind)
        return RouteOutcome(OutcomeKind.ERROR, message=BAD_DECISION_MESSAGE, error_kind=e.kind)
    except JevError as e:
        log.info("Jev unavailable: %s", e)
        decision_log.record(text, questions_version=QUESTIONS_VERSION, error=e.kind)
        return unavailable(e.kind)

    ai = to_ai_route(jev, act, ask)
    decision_log.record(
        text,
        model=jev.model,
        request_id=jev.request_id,
        questions_version=QUESTIONS_VERSION,
        answer=jev.intent,
        confidence=jev.confidence,
        probabilities=jev.probabilities,
        destructive_risk=jev.destructive_risk,
        gate=ai.gate.value,
        act_threshold=act,
        ask_threshold=ask,
        latency_ms=jev.latency_ms,
        input_tokens=jev.input_tokens,
    )
    return RouteOutcome(OutcomeKind.AI, ai=ai, decision=decision_for(ai, text, cfg))


def route(
    text: str,
    session: Session,
    cfg: AppConfig,
    apps: AppRegistry,
    client: Classifier,
    history: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
) -> RouteOutcome:
    """Full chain, blocking. The GUI calls the two halves itself so Jev runs on a worker."""
    ctx = DetectContext.create(session.cwd, session.env, cfg, apps)
    local = route_local(text, session, history, ctx)
    if local is not None:
        return local
    ok, reason = jev_available(cfg, env)
    if not ok:
        return unavailable(reason)
    state = build_jev_state(text, session.cwd, session.env, cfg, apps)
    return route_ai(text, state, client, cfg)


# --- display -----------------------------------------------------------------------------------


def format_decision(ai: AiRoute) -> str:
    line = f"[AI] intent: {ai.jev_intent} · confidence {ai.confidence:.2f}"
    if ai.destructive_risk >= DESTRUCTIVE_RISK_THRESHOLD:
        line += f" · may change system state ({ai.destructive_risk:.2f})"
    return line


def format_choices(ai: AiRoute, limit: int = 3) -> str:
    """Plain-text chooser: the likeliest options (Stage 10 makes these clickable)."""
    options = [(label, p) for label, p in ai.alternatives if label != "unknown"][:limit]
    if not options:
        return "Try a shell command, a path, a URL or `search …`."
    parts = [
        f"{i}) {CHOICE_LABELS.get(label, label)} {p:.0%}" for i, (label, p) in enumerate(options, 1)
    ]
    return "Did you mean: " + " · ".join(parts)
