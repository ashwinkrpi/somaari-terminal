"""Canned Jev answers for tests: real SDK parsing over an httpx2 MockTransport, or a fake client."""

from __future__ import annotations

import json

import httpx2
from pydantic import ValidationError

from somaari_terminal.ai.jev_client import JevBadResponse, JevDecision, TargetDecision
from somaari_terminal.ai.jev_questions import JEV_INTENTS, NONE_OPTION

TEST_KEY = "ts-test-" + "k" * 24


def probabilities(winner: str, p: float) -> dict[str, float]:
    rest = (1.0 - p) / (len(JEV_INTENTS) - 1)
    return {name: (p if name == winner else rest) for name in JEV_INTENTS}


def api_body(
    intent: str = "web_search", confidence: float = 0.93, risk: float = 0.04, p: float = 0.95
) -> dict:
    return {
        "model": "jev-1.13.0",
        "answers": {
            "intent": {
                "type": "choice",
                "choice": intent,
                "confidence": confidence,
                "probabilities": probabilities(intent, p),
            },
            "destructive": {"type": "noul", "noul": risk},
        },
        "usage": {"input_tokens": 700, "output_tokens": 40},
    }


class Recorder:
    """httpx2 MockTransport handler returning queued responses and keeping the requests."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, httpx2.Response):
            return item
        return httpx2.Response(200, json=item, headers={"x-typesafe-request-id": "req-1"})

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self)


def decision(
    intent: str = "web_search", confidence: float = 0.93, risk: float = 0.04, p: float = 0.95
) -> JevDecision:
    return JevDecision(
        intent=intent,
        confidence=confidence,
        probabilities=probabilities(intent, p),
        destructive_risk=risk,
        model="jev-1.13.0",
        request_id="req-1",
        latency_ms=120,
        input_tokens=700,
    )


def target_body(choice: str, ids: list[str], confidence=0.97, exists=0.95, p=0.97) -> dict:
    options = [*ids, NONE_OPTION]
    rest = (1.0 - p) / (len(options) - 1)
    return {
        "model": "jev-1.13.0",
        "answers": {
            "target": {
                "type": "choice",
                "choice": choice,
                "confidence": confidence,
                "probabilities": {o: (p if o == choice else rest) for o in options},
            },
            "target_exists": {"type": "noul", "noul": exists},
        },
        "usage": {"input_tokens": 400, "output_tokens": 30},
    }


def target(choice: str, confidence=0.97, exists=0.95, p=0.97):
    """A TargetDecision factory: FakeClassifier fills in the offered ids."""
    return {"choice": choice, "confidence": confidence, "exists": exists, "p": p}


class FakeClassifier:
    """Stands in for JevClient in router/GUI tests: returns or raises what it was given.

    `target` is a target() spec, a callable(ids) -> spec, or an exception.
    """

    def __init__(self, result, target=None):
        self.result = result
        self.target = target
        self.states: list = []
        self.target_states: list = []

    def classify(self, state):
        self.states.append(state)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def resolve_target(self, state, ids):
        self.target_states.append(state)
        spec = self.target(ids) if callable(self.target) else self.target
        if isinstance(spec, Exception):
            raise spec
        if spec is None:
            raise AssertionError("resolve_target called but no target answer configured")
        options = [*ids, NONE_OPTION]
        rest = (1.0 - spec["p"]) / (len(options) - 1)
        try:
            return TargetDecision(
                choice=spec["choice"],
                confidence=spec["confidence"],
                probabilities={o: (spec["p"] if o == spec["choice"] else rest) for o in options},
                exists=spec["exists"],
                options=tuple(options),
                model="jev-1.13.0",
                request_id="req-2",
                latency_ms=90,
            )
        except ValidationError:  # like JevClient: an id we never offered
            raise JevBadResponse("invalid decision received") from None

    def close(self):
        pass
