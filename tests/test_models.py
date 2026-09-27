"""RouteDecision: strict validation, extra fields forbidden, per-intent required fields."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from somaari_ai.models import Intent, RouteDecision


@pytest.mark.parametrize(
    "fields",
    [
        {"intent": Intent.SHELL, "command": "ls"},
        {"intent": Intent.URL, "target": "https://github.com"},
        {"intent": Intent.FILE, "target": "/home/pi/x.pdf"},
        {"intent": Intent.DIRECTORY, "target": "/home/pi"},
        {"intent": Intent.WEB_SEARCH, "search_query": "pi gpio"},
        {"intent": Intent.APPLICATION, "application": "vs code"},
        {"intent": Intent.UNKNOWN, "reason": "not found: x"},
        {"intent": Intent.ASK_AI},
        {"intent": Intent.HELP},
    ],
)
def test_valid_decisions(fields):
    decision = RouteDecision(source="detector", **fields)
    assert decision.intent is fields["intent"]
    assert decision.candidates_considered == []


@pytest.mark.parametrize(
    ("fields", "fragment"),
    [
        ({"intent": Intent.SHELL}, "non-empty command"),
        ({"intent": Intent.SHELL, "command": "  "}, "non-empty command"),
        ({"intent": Intent.URL, "target": "file:///etc/passwd"}, "http(s)"),
        ({"intent": Intent.URL, "target": "javascript:alert(1)"}, "http(s)"),
        ({"intent": Intent.URL, "target": "https://"}, "http(s)"),
        ({"intent": Intent.FILE}, "non-empty target"),
        ({"intent": Intent.WEB_SEARCH, "search_query": ""}, "non-empty search_query"),
        ({"intent": Intent.APPLICATION}, "non-empty application"),
        ({"intent": Intent.SHELL, "command": "ls", "extra": 1}, "extra"),
        ({"intent": Intent.SHELL, "command": "ls", "confidence": 1.5}, "confidence"),
        ({"intent": Intent.SHELL, "command": "ls", "confidence": -0.1}, "confidence"),
        ({"intent": Intent.SHELL, "command": "ls", "confidence": "0.5"}, "confidence"),
        ({"intent": "shell", "command": "ls"}, "intent"),  # strict: no str -> enum coercion
        ({"intent": Intent.SHELL, "command": 5}, "command"),
    ],
)
def test_invalid_decisions(fields, fragment):
    with pytest.raises(ValidationError) as exc:
        RouteDecision(source="detector", **fields)
    assert fragment in str(exc.value)


def test_unknown_source_rejected():
    with pytest.raises(ValidationError, match="source"):
        RouteDecision(intent=Intent.SHELL, source="ai", command="ls")


def test_json_round_trip_accepts_enum_values():
    # Boundaries (Jev/generator later) validate JSON, where enums arrive as strings.
    raw = '{"intent": "url", "source": "jev", "target": "https://x.org", "confidence": 0.9}'
    decision = RouteDecision.model_validate_json(raw)
    assert decision.intent is Intent.URL and decision.confidence == 0.9


def test_frozen():
    decision = RouteDecision(intent=Intent.SHELL, source="user", command="ls")
    with pytest.raises(ValidationError):
        decision.command = "rm -rf /"
