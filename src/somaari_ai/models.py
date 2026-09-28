"""Routing types shared by the detector, Jev and the generator. Validated strictly at boundaries."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Intent(StrEnum):
    SHELL = "shell"
    URL = "url"
    FILE = "file"
    DIRECTORY = "directory"
    APPLICATION = "application"
    WEB_SEARCH = "web_search"
    ASK_AI = "ask_ai"
    HELP = "help"
    UNKNOWN = "unknown"


# "user": the command text is exactly what the user typed (security treats it as user origin).
Source = Literal["user", "detector", "jev", "generator"]


class RouteDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    intent: Intent
    source: Source
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    command: str | None = None
    target: str | None = None  # URL for url; absolute path for file/directory
    search_query: str | None = None
    application: str | None = None
    reason: str = ""
    candidates_considered: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _fields_for_intent(self) -> RouteDecision:
        required = {
            Intent.SHELL: ("command", self.command),
            Intent.URL: ("target", self.target),
            Intent.FILE: ("target", self.target),
            Intent.DIRECTORY: ("target", self.target),
            Intent.WEB_SEARCH: ("search_query", self.search_query),
            Intent.APPLICATION: ("application", self.application),
        }.get(self.intent)
        if required and not (required[1] or "").strip():
            raise ValueError(f"{self.intent.value} decision needs a non-empty {required[0]}")
        if self.intent is Intent.URL:
            parts = urlsplit(self.target or "")
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError("url target must be an http(s) URL")
        return self


class Gate(StrEnum):
    """What the router does with a Jev answer, by confidence (thresholds: ai/jev_questions.py)."""

    ACT = "act"  # confident: carry the intent out (only web_search/help do so in Stage 6)
    CHOOSE = "choose"  # plausible: show the chooser
    UNSURE = "unsure"  # not confident: say so, show the chooser


class AiRoute(BaseModel):
    """Jev's routing answer mapped onto our intents, for display, execution and logging."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    jev_intent: str  # the option label Jev picked (e.g. "shell_request")
    intent: Intent
    confidence: float = Field(ge=0.0, le=1.0)
    gate: Gate
    destructive_risk: float = Field(ge=0.0, le=1.0)
    alternatives: list[tuple[str, float]] = Field(default_factory=list)  # (label, p), best first
    latency_ms: int = Field(default=0, ge=0)
