"""Routing: builtins → deterministic detector → Jev.

route_local() is fast and runs on the GUI thread; route_ai() blocks on the network and runs on
the worker pool. route() chains both (blocking) for scripts and tests. No GUI imports.

Jev picks one of our intent options; the router maps it to an Intent and gates on confidence
(thresholds from ai/jev_questions.py, overridable in config). web_search and help are carried
out; a confident open_* intent triggers a second request in which Jev picks one of the real
candidates candidates.py gathered — the path opened is always the candidate's, never Jev's.
A confident shell_request / ask_ai goes to the generator (ai/generator.py, started by the
caller) — or, when no generator is available, to "No AI generator available." + a chooser.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from somaari_ai.ai import decision_log
from somaari_ai.ai.generator import NO_GENERATOR_MESSAGE, Proposal
from somaari_ai.ai.jev_client import (
    JevBadResponse,
    JevDecision,
    JevError,
    JevUnavailable,
    TargetDecision,
    jev_available,
)
from somaari_ai.ai.jev_questions import (
    DESTRUCTIVE_RISK_THRESHOLD,
    NONE_OPTION,
    QUESTIONS_VERSION,
    TARGET_EXISTS_THRESHOLD,
    thresholds,
)
from somaari_ai.builtins import BuiltinResult, run_builtin
from somaari_ai.candidates import OPEN_INTENTS, Candidate, RecentPath, gather
from somaari_ai.config import AppConfig
from somaari_ai.context import build_jev_state, build_target_state, recent_paths, recent_turns
from somaari_ai.detector import DetectContext, detect, search_query
from somaari_ai.history import Turn
from somaari_ai.models import AiRoute, Gate, Intent, RouteDecision
from somaari_ai.openers import AppRegistry
from somaari_ai.session import Session

log = logging.getLogger(__name__)

# Messages from docs/BUILD-PLAN.md Part E.
UNAVAILABLE_MESSAGE = "AI routing unavailable — type a command, path or URL."
BAD_DECISION_MESSAGE = "Router error: invalid decision received."
UNSURE_MESSAGE = "I couldn't confidently work out what you want."
NO_CANDIDATES_MESSAGE = (
    "Nothing here matches — type a path, or `cd` to the right folder and try again."
)
CHOOSE_TARGET_MESSAGE = "I couldn't tell which one you mean — click one:"
MAX_CHOICES = 5

# Jev intents that need the generator (an LLM) to be carried out.
GENERATOR_INTENTS = frozenset({"shell_request", "ask_ai"})

# The no-generator chooser: action id → label (docs/BUILD-PLAN.md Stage 8 item 4).
NO_GENERATOR_ACTIONS: dict[str, str] = {
    "search": "search the web for it",
    "type": "type the command myself",
    "cancel": "cancel",
}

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
    # Target resolution (open_*): the pick, or up to MAX_CHOICES candidates for the chooser.
    target: TargetDecision | None = None
    target_label: str = ""  # the picked candidate's display text
    choices: tuple[Candidate, ...] = ()
    note: str = ""  # shown after the [AI] line (e.g. nothing to choose from)
    no_generator: bool = False  # a generator intent, but no generator is available


class Classifier(Protocol):
    def classify(self, state: Any) -> JevDecision: ...

    def resolve_target(self, state: Any, ids: list[str]) -> TargetDecision: ...


# (jev intent, request text) -> real candidates; closed over cwd/env/apps by the caller.
Gatherer = Callable[[str, str], list[Candidate]]


def make_gatherer(
    cwd,
    env: Mapping[str, str],
    cfg: AppConfig,
    apps: AppRegistry,
    recent: Sequence[RecentPath] = (),
) -> Gatherer:
    """`recent`: paths earlier turns listed or opened (context.recent_paths), offered first."""
    return lambda intent, text: gather(intent, text, cwd, env, cfg, apps, recent=recent)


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
    """A RouteDecision for intents that need nothing more, only when Jev is confident.

    shell_request / ask_ai need the generator and open_* a real target, so they get none here;
    a Jev decision can never fall back to running the raw text.
    """
    if ai.gate is not Gate.ACT:
        return None
    common = {"source": "jev", "confidence": ai.confidence, "reason": f"Jev: {ai.jev_intent}"}
    if ai.intent is Intent.WEB_SEARCH:
        query = web_query(text, cfg.search.prefixes)
        return RouteDecision(intent=Intent.WEB_SEARCH, search_query=query, **common)
    if ai.intent in (Intent.HELP, Intent.UNKNOWN):
        return RouteDecision(intent=ai.intent, **common)
    return None


def _failure(text: str, error: JevError, stage: str) -> RouteOutcome:
    if isinstance(error, JevUnavailable):
        return unavailable(error.kind)
    decision_log.record(text, kind=stage, questions_version=QUESTIONS_VERSION, error=error.kind)
    if isinstance(error, JevBadResponse):
        return RouteOutcome(OutcomeKind.ERROR, message=BAD_DECISION_MESSAGE, error_kind=error.kind)
    log.info("Jev unavailable: %s", error)
    return unavailable(error.kind)


def route_ai(
    text: str,
    state: Any,
    client: Classifier,
    cfg: AppConfig,
    gatherer: Gatherer | None = None,
    generator_ok: bool = True,
) -> RouteOutcome:
    """Ask Jev and map the answer. Blocks on the network; never raises for Jev failures.

    With a gatherer, a confident open_* intent goes on to target resolution. Without a usable
    generator (`generator_ok` false) a confident shell_request/ask_ai is not routed there.
    """
    act, ask = thresholds(cfg)
    try:
        jev = client.classify(state)
    except JevError as e:
        return _failure(text, e, "intent")

    ai = to_ai_route(jev, act, ask)
    decision_log.record(
        text,
        kind="intent",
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
    if gatherer is not None and ai.gate is Gate.ACT and ai.jev_intent in OPEN_INTENTS:
        return resolve_target(text, ai, state, client, cfg, gatherer, act)
    if not generator_ok and ai.gate is Gate.ACT and ai.jev_intent in GENERATOR_INTENTS:
        return RouteOutcome(OutcomeKind.AI, ai=ai, note=NO_GENERATOR_MESSAGE, no_generator=True)
    return RouteOutcome(OutcomeKind.AI, ai=ai, decision=decision_for(ai, text, cfg))


def resolve_target(
    text: str,
    ai: AiRoute,
    state: Any,
    client: Classifier,
    cfg: AppConfig,
    gatherer: Gatherer,
    act: float,
) -> RouteOutcome:
    """Second request: Jev picks one gathered candidate by id; code maps the id back."""
    found = gatherer(ai.jev_intent, text)
    if not found:
        return RouteOutcome(OutcomeKind.AI, ai=ai, note=NO_CANDIDATES_MESSAGE)
    by_id = {c.id: c for c in found}
    folder = state.get("current_folder", "") if isinstance(state, Mapping) else ""
    turns = state.get("recent_turns", []) if isinstance(state, Mapping) else []
    earlier = [t["request"] for t in turns if isinstance(t, Mapping) and t.get("request")]
    try:
        target_state = build_target_state(text, folder, found, earlier)
        target = client.resolve_target(target_state, list(by_id))
    except JevError as e:
        return _failure(text, e, "target")

    picked = by_id.get(target.choice)  # None for "none"
    confident = (
        picked is not None and target.confidence >= act and target.exists >= TARGET_EXISTS_THRESHOLD
    )
    decision_log.record(
        text,
        kind="target",
        model=target.model,
        request_id=target.request_id,
        questions_version=QUESTIONS_VERSION,
        intent=ai.jev_intent,
        n_candidates=len(found),
        answer=target.choice,  # an opaque id; labels and paths are never logged
        answer_kind=picked.kind if picked else NONE_OPTION,
        confidence=target.confidence,
        exists=target.exists,
        opened=confident,
        latency_ms=target.latency_ms,
    )
    if confident and picked is not None:
        return RouteOutcome(
            OutcomeKind.AI,
            ai=ai,
            decision=candidate_decision(picked, target.confidence),
            target=target,
            target_label=picked.display,
        )
    ranked = [by_id[i] for i, _ in target.ranked() if i in by_id]
    return RouteOutcome(OutcomeKind.AI, ai=ai, target=target, choices=tuple(ranked[:MAX_CHOICES]))


def candidate_decision(candidate: Candidate, confidence: float | None = None) -> RouteDecision:
    """The RouteDecision for a gathered candidate: its own path or app, nothing else."""
    common = {"source": "jev", "confidence": confidence, "reason": f"candidate {candidate.id}"}
    if candidate.kind == "application":
        return RouteDecision(
            intent=Intent.APPLICATION, application=candidate.app_name or "", **common
        )
    intent = Intent.DIRECTORY if candidate.kind == "directory" else Intent.FILE
    return RouteDecision(intent=intent, target=candidate.path or "", **common)


def route(
    text: str,
    session: Session,
    cfg: AppConfig,
    apps: AppRegistry,
    client: Classifier,
    history: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    turns: Sequence[Turn] = (),
) -> RouteOutcome:
    """Full chain, blocking. The GUI calls the two halves itself so Jev runs on a worker.

    `turns`: earlier turns of this session (history.py), oldest first, current one excluded.
    """
    ctx = DetectContext.create(session.cwd, session.env, cfg, apps)
    local = route_local(text, session, history, ctx)
    if local is not None:
        return local
    ok, reason = jev_available(cfg, env)
    if not ok:
        return unavailable(reason)
    state = build_jev_state(text, session.cwd, session.env, cfg, apps, recent_turns(turns, cfg))
    gatherer = make_gatherer(session.cwd, session.env, cfg, apps, recent_paths(turns))
    return route_ai(text, state, client, cfg, gatherer)


# --- display -----------------------------------------------------------------------------------


def format_decision(ai: AiRoute) -> str:
    line = f"[AI] intent: {ai.jev_intent} · confidence {ai.confidence:.2f}"
    if ai.destructive_risk >= DESTRUCTIVE_RISK_THRESHOLD:
        line += f" · may change system state ({ai.destructive_risk:.2f})"
    return line


def format_target(outcome: RouteOutcome) -> str:
    """`[AI] target: README.md — ~/code/x · yesterday · confidence 0.97`."""
    if outcome.target is None:
        return ""
    return f"[AI] target: {outcome.target_label} · confidence {outcome.target.confidence:.2f}"


def format_choices(ai: AiRoute, limit: int = 3, generator_ok: bool = True) -> str:
    """Plain-text chooser: the likeliest options (Stage 10 makes these clickable).

    Without a generator, "run a command" and "ask AI" aren't offered.
    """
    skip = {"unknown"} if generator_ok else {"unknown", *GENERATOR_INTENTS}
    options = [(label, p) for label, p in ai.alternatives if label not in skip][:limit]
    if not options:
        return "Try a shell command, a path, a URL or `search …`."
    parts = [
        f"{i}) {CHOICE_LABELS.get(label, label)} {p:.0%}" for i, (label, p) in enumerate(options, 1)
    ]
    return "Did you mean: " + " · ".join(parts)


def format_proposal(p: Proposal) -> str:
    """`[AI via openrouter · model] proposed: <command> — <explanation>` (or `cannot: …`)."""
    via = f"[AI via {p.provider} · {p.model}]"
    if p.cannot:
        why = p.explanation or "cannot: no command for that"
        return f"{via} {why if why.lower().startswith('cannot') else 'cannot: ' + why}"
    return f"{via} proposed: {p.command} — {p.explanation}"


def risk_hint(ai: AiRoute) -> bool:
    """Jev's destructive-risk judgement as security.validate's ai_risk_hint (can only raise)."""
    return ai.destructive_risk >= DESTRUCTIVE_RISK_THRESHOLD
