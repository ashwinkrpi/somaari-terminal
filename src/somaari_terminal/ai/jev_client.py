"""Thin, typed wrapper around the official TypeSafe SDK for the Jev routing request.

Blocking by design: call classify() from the worker pool (never the GUI thread). One SDK
client is built lazily and reused (HTTP keep-alive); it is safe to share between threads.
The SDK is imported lazily (~240 ms) so the window opens without it.

Errors come out as a small JevError hierarchy with redacted messages; the key never appears.
"""

from __future__ import annotations

import functools
import logging
import os
import threading
import time
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from somaari_terminal.ai.jev_questions import (
    DESTRUCTIVE_QUESTION_ID,
    INTENT_QUESTION_ID,
    JEV_INTENTS,
    NONE_OPTION,
    TARGET_EXISTS_QUESTION_ID,
    TARGET_QUESTION_ID,
    build_questions,
    build_target_questions,
)
from somaari_terminal.config import AppConfig
from somaari_terminal.redact import redact_text

API_KEY_ENV = "TYPESAFE_API_KEY"

log = logging.getLogger(__name__)

# At DEBUG the SDK logs request bodies (the user's text) unredacted; keep it quiet by default.
_sdk_log = logging.getLogger("typesafe_sdk")
if _sdk_log.level == logging.NOTSET:
    _sdk_log.setLevel(logging.WARNING)


class JevError(Exception):
    kind = "error"

    def __init__(self, message: str):
        super().__init__(redact_text(message))


class JevUnavailable(JevError):
    """Not attempted: AI routing disabled, cloud off, or no API key."""

    kind = "unavailable"


class JevAuthError(JevError):
    kind = "auth"


class JevRateLimited(JevError):
    kind = "rate_limit"


class JevOffline(JevError):
    """No usable answer from the service: network down, timeout, or 5xx after retries."""

    kind = "offline"


class JevBadResponse(JevError):
    """The request was rejected or the answer didn't match the questions we asked."""

    kind = "bad_response"


class JevDecision(BaseModel):
    """Jev's answer to the routing request, validated against the options we supplied."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: str
    confidence: float = Field(ge=0.0, le=1.0)
    probabilities: dict[str, float]
    destructive_risk: float = Field(ge=0.0, le=1.0)
    model: str
    request_id: str | None = None
    latency_ms: int = Field(ge=0)
    input_tokens: int | None = None

    @model_validator(mode="after")
    def _within_options(self) -> JevDecision:
        if self.intent not in JEV_INTENTS:
            raise ValueError(f"intent {self.intent!r} is not one of our options")
        unknown = set(self.probabilities) - set(JEV_INTENTS)
        if unknown:
            raise ValueError(f"probabilities for unknown options: {sorted(unknown)}")
        if any(not 0.0 <= p <= 1.0 for p in self.probabilities.values()):
            raise ValueError("probabilities must be within 0..1")
        return self

    def ranked(self) -> list[tuple[str, float]]:
        """Options by probability, highest first."""
        return sorted(self.probabilities.items(), key=lambda kv: kv[1], reverse=True)


class TargetDecision(BaseModel):
    """Jev's pick among candidate ids (or "none"), plus whether any candidate fits at all."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    choice: str
    confidence: float = Field(ge=0.0, le=1.0)
    probabilities: dict[str, float]
    exists: float = Field(ge=0.0, le=1.0)
    options: tuple[str, ...]  # the ids we offered, "none" included
    model: str
    request_id: str | None = None
    latency_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def _within_options(self) -> TargetDecision:
        if self.choice not in self.options:
            raise ValueError(f"target {self.choice!r} was not offered")
        unknown = set(self.probabilities) - set(self.options)
        if unknown:
            raise ValueError(f"probabilities for ids never offered: {sorted(unknown)}")
        if any(not 0.0 <= p <= 1.0 for p in self.probabilities.values()):
            raise ValueError("probabilities must be within 0..1")
        return self

    def ranked(self) -> list[tuple[str, float]]:
        return sorted(self.probabilities.items(), key=lambda kv: kv[1], reverse=True)


def jev_available(cfg: AppConfig, env: Mapping[str, str] | None = None) -> tuple[bool, str]:
    """(available, reason) from config and key presence only — no network."""
    if not (cfg.router.ai_routing and cfg.jev.enabled):
        return False, "disabled"
    if not cfg.privacy.allow_cloud:
        return False, "cloud off"
    if not ((env if env is not None else os.environ).get(API_KEY_ENV) or "").strip():
        return False, "no key"
    return True, "ok"


@functools.cache
def _response_model(choice_id: str, noul_id: str) -> type:
    """SystemOneResponse with one Choice + one Noul answer as required fields (SDK validates)."""
    from pydantic import create_model
    from typesafe_sdk import ChoiceAnswer, NoulAnswer, SystemOneResponse

    return create_model(
        f"Jev_{choice_id}_Response",
        __base__=SystemOneResponse,
        **{choice_id: (ChoiceAnswer, ...), noul_id: (NoulAnswer, ...)},
    )


class JevClient:
    def __init__(self, cfg: AppConfig, transport: Any = None):
        """`transport` (an httpx2 transport) is for tests only."""
        self._cfg = cfg
        self._transport = transport
        self._client: Any = None
        self._lock = threading.Lock()

    def available(self) -> tuple[bool, str]:
        return jev_available(self._cfg)

    def _sdk_client(self) -> Any:
        with self._lock:
            if self._client is None:
                from typesafe_sdk import RetryPolicy, TypeSafeClient, TypeSafeError

                try:
                    self._client = TypeSafeClient(
                        api_key=os.environ.get(API_KEY_ENV, ""),
                        model=self._cfg.jev.model,
                        timeout=self._cfg.jev.timeout_s,
                        retry=RetryPolicy(
                            max_retries=self._cfg.jev.max_retries,
                            timeout=self._cfg.router.timeout_s,
                        ),
                        transport=self._transport,
                    )
                except TypeSafeError as e:  # malformed key; the SDK keeps it out of the message
                    raise JevAuthError(f"TypeSafe API key rejected: {e}") from None
            return self._client

    def _ask(self, state: Any, questions: dict, choice_id: str, noul_id: str) -> tuple:
        """One request; returns (response, latency_ms). Maps SDK errors to JevError types."""
        ok, reason = self.available()
        if not ok:
            raise JevUnavailable(f"Jev not available ({reason})")
        import typesafe_sdk as ts

        client = self._sdk_client()
        started = time.monotonic()
        try:
            response = client.system_one(
                state, questions, response_model=_response_model(choice_id, noul_id)
            )
        # Order matters: the validation error subclasses TypeSafeAPIError.
        except ts.TypeSafeAPIResponseValidationError as e:
            raise JevBadResponse(f"invalid decision received ({e.field_path})") from None
        except (ts.TypeSafeAuthenticationError, ts.TypeSafePermissionDeniedError) as e:
            raise JevAuthError(f"TypeSafe rejected the API key ({e.status})") from None
        except ts.TypeSafeRateLimitError:
            raise JevRateLimited("TypeSafe rate limit reached") from None
        except ts.TypeSafeInternalServerError as e:
            raise JevOffline(f"TypeSafe service error ({e.status})") from None
        except ts.TypeSafeAPIError as e:
            raise JevBadResponse(f"TypeSafe rejected the request ({e.status})") from None
        except ts.TypeSafeAPITimeoutError:
            raise JevOffline("TypeSafe timed out") from None
        except ts.TypeSafeAPIConnectionError:
            raise JevOffline("cannot reach TypeSafe") from None
        return response, round((time.monotonic() - started) * 1000)

    def classify(self, state: Any) -> JevDecision:
        """Ask the intent Choice + destructive-risk Noul in one request. Blocks; use a worker."""
        response, latency_ms = self._ask(
            state, build_questions(), INTENT_QUESTION_ID, DESTRUCTIVE_QUESTION_ID
        )
        intent = getattr(response, INTENT_QUESTION_ID)
        risk = getattr(response, DESTRUCTIVE_QUESTION_ID)
        try:
            return JevDecision(
                intent=intent.choice,
                confidence=intent.confidence,
                probabilities=dict(intent.probabilities or {}),
                destructive_risk=risk.noul,
                model=response.model,
                request_id=response.request_id,
                latency_ms=latency_ms,
                input_tokens=response.usage.input_tokens if response.usage else None,
            )
        except ValidationError as e:
            log.warning("Jev answer outside our options: %s", e.errors()[0]["msg"])
            raise JevBadResponse("invalid decision received") from None

    def resolve_target(self, state: Any, ids: list[str]) -> TargetDecision:
        """Pick one of the candidate ids listed in state (or "none"). Blocks; use a worker."""
        response, latency_ms = self._ask(
            state,
            build_target_questions(ids),
            TARGET_QUESTION_ID,
            TARGET_EXISTS_QUESTION_ID,
        )
        target = getattr(response, TARGET_QUESTION_ID)
        exists = getattr(response, TARGET_EXISTS_QUESTION_ID)
        try:
            return TargetDecision(
                choice=target.choice,
                confidence=target.confidence,
                probabilities=dict(target.probabilities or {}),
                exists=exists.noul,
                options=(*ids, NONE_OPTION),
                model=response.model,
                request_id=response.request_id,
                latency_ms=latency_ms,
            )
        except ValidationError as e:
            log.warning("Jev target outside our candidates: %s", e.errors()[0]["msg"])
            raise JevBadResponse("invalid decision received") from None

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None
