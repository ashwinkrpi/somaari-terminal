"""The LLM generator: one proposed shell command, or a streamed text answer.

Providers are tried in `generator.providers` order (default: OpenRouter's free router, then
Claude); Ollama joins only when `ollama.enabled`. Any provider error moves on to the next
provider. An answer that isn't a valid proposal is retried once on the same provider first. A
valid answer, including "cannot", is final.

Blocking by design: call from the worker pool. Provider modules (and httpx2) are imported
only when a provider is first needed. No GUI imports.

What leaves the Pi: the request, the OS name, the shell, the current folder (a name only,
unless privacy.share_paths) and short summaries of recent turns (context.py); for "summarise
that" also a capped, redacted tail of the last command's output. Never environment variables,
.env contents or full output. Cloud providers refuse to send anything when
privacy.allow_cloud is false.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from somaari_terminal.config import DEFAULT_CONFIG_PATH, AppConfig
from somaari_terminal.redact import redact_text

log = logging.getLogger(__name__)

PROMPTS_DIR = DEFAULT_CONFIG_PATH.parents[1] / "prompts"
COMMAND_PROMPT = "command_generator.txt"
ANSWER_PROMPT = "answer.txt"

# Messages from the build plan's acceptance list.
NO_GENERATOR_MESSAGE = "No AI generator available."
BAD_PROPOSAL_MESSAGE = "Router error: invalid proposal received."
UNAVAILABLE_PREFIX = "AI generator unavailable"

MAX_COMMAND_CHARS = 1000
MAX_EXPLANATION_CHARS = 500

# Shared by every provider's structured-output request (Claude requires additionalProperties).
COMMAND_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "command": {"type": "string", "description": "One bash command line, or empty."},
        "explanation": {"type": "string", "description": "One short sentence."},
    },
    "required": ["command", "explanation"],
    "additionalProperties": False,
}
COMMAND_SCHEMA_NAME = "command_proposal"


# --- errors ------------------------------------------------------------------------------------

ErrorKind = Literal[
    "unavailable",  # not attempted: disabled, cloud off, no key, Ollama not running
    "offline",  # connection failed
    "timeout",
    "rate_limit",
    "server",  # 5xx / no provider could serve the request
    "auth",  # bad key, no credits, forbidden
    "bad_request",  # other 4xx
    "invalid",  # answered, but not a usable proposal/answer
]


class ProviderError(Exception):
    def __init__(self, kind: ErrorKind, message: str):
        super().__init__(redact_text(message))
        self.kind = kind


# Cloud provider → its key's environment variable (keys only ever come from .env).
CLOUD_KEYS = {"openrouter": "OPENROUTER_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


def cloud_available(cfg: AppConfig, key_env: str) -> tuple[bool, str]:
    if not cfg.privacy.allow_cloud:
        return False, "cloud off"
    if not (os.environ.get(key_env) or "").strip():
        return False, "no key"
    return True, "ok"


def status_error(status: int, detail: str = "") -> ProviderError:
    """HTTP status → ProviderError kind (every kind moves the chain on to the next provider)."""
    suffix = f": {detail}" if detail else ""
    if status == 408:
        return ProviderError("timeout", f"timed out ({status}){suffix}")
    if status == 429:
        return ProviderError("rate_limit", f"rate limited ({status}){suffix}")
    if status >= 500:
        return ProviderError("server", f"service error ({status}){suffix}")
    # Anthropic reports an empty credit balance as a 400; it is an account problem, not ours.
    if status in (401, 402, 403) or "credit balance" in detail.lower():
        return ProviderError("auth", f"key rejected or no credits ({status}){suffix}")
    return ProviderError("bad_request", f"request rejected ({status}){suffix}")


class GeneratorError(Exception):
    """Every provider failed; `message` is what the user sees. Nothing may run."""

    def __init__(self, message: str, attempts: list[Attempt] | None = None):
        super().__init__(message)
        self.message = message
        self.attempts = attempts or []


# --- models ------------------------------------------------------------------------------------


class CommandProposal(BaseModel):
    """The only shape accepted from a model. Anything else is invalid."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    command: str = Field(max_length=MAX_COMMAND_CHARS)
    explanation: str = Field(max_length=MAX_EXPLANATION_CHARS)

    @property
    def cannot(self) -> bool:
        return not self.command.strip() or self.explanation.strip().lower().startswith("cannot")


class RecentTurn(BaseModel):
    """One earlier request as AI services see it: a summary, never full output (context.py)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request: str
    handled_as: str
    folder: str
    command: str = ""
    exit_code: int | None = None
    output_lines: int = 0
    output_excerpt: list[str] = Field(default_factory=list)
    listed_files: list[str] = Field(default_factory=list)
    opened: list[str] = Field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        return self.model_dump(exclude_defaults=True)


class GenContext(BaseModel):
    """Everything the command generator is told. Deliberately small (see module docstring)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request: str
    os: str
    shell: str = "bash"
    current_folder: str
    recent_turns: list[RecentTurn] = Field(default_factory=list)  # oldest first

    def payload(self) -> dict[str, Any]:
        data = self.model_dump(exclude={"recent_turns"})
        if self.recent_turns:
            data["recent_turns"] = [t.payload() for t in self.recent_turns]
        return data


_FENCE = re.compile(r"\A```(?:json)?\s*\n?(.*?)\n?```\Z", re.DOTALL | re.IGNORECASE)


def parse_proposal(text: str) -> CommandProposal:
    """Strict: exactly one JSON object with command + explanation (one ``` fence tolerated)."""
    body = text.strip()
    m = _FENCE.match(body)
    if m:
        body = m.group(1).strip()
    try:
        return CommandProposal.model_validate_json(body)
    except ValidationError as e:
        raise ProviderError("invalid", f"invalid proposal: {e.errors()[0]['msg']}") from None


@dataclass(frozen=True)
class Reply:
    text: str
    model: str


@dataclass(frozen=True)
class Attempt:
    provider: str
    kind: str  # an ErrorKind, or "ok"
    detail: str = ""


@dataclass(frozen=True)
class Proposal:
    command: str
    explanation: str
    cannot: bool
    provider: str
    model: str
    latency_ms: int
    attempts: tuple[Attempt, ...] = ()


@dataclass(frozen=True)
class AnswerEvent:
    kind: Literal["header", "text", "error"]
    text: str = ""
    provider: str = ""
    model: str = ""


# --- providers ---------------------------------------------------------------------------------


class Provider(Protocol):
    name: str

    def available(self) -> tuple[bool, str]:
        """(usable, reason). Cloud: config + key only. Ollama: a cached local probe."""
        ...

    def complete_json(self, system: str, user: str, max_tokens: int) -> Reply:
        """One request for a CommandProposal-shaped JSON object. Raises ProviderError."""
        ...

    def stream_text(
        self, system: str, user: str, max_tokens: int, cancel: threading.Event | None
    ) -> Iterator[tuple[str, str]]:
        """Yield (model, text chunk); stop early once `cancel` is set. Raises ProviderError."""
        ...

    def close(self) -> None: ...


def provider_chain(cfg: AppConfig) -> list[str]:
    """Configured order; Ollama only when enabled (appended last if not listed)."""
    names = [n for n in cfg.generator.providers if n != "ollama" or cfg.ollama.enabled]
    if cfg.ollama.enabled and "ollama" not in names:
        names.append("ollama")
    return names


def build_provider(name: str, cfg: AppConfig) -> Provider:
    """Imports the provider module on first use only."""
    if name == "openrouter":
        from somaari_terminal.ai.openrouter_client import OpenRouterClient

        return OpenRouterClient(cfg)
    if name == "anthropic":
        from somaari_terminal.ai.anthropic_client import AnthropicClient

        return AnthropicClient(cfg)
    if name == "ollama":
        from somaari_terminal.ai.ollama_client import OllamaClient

        return OllamaClient(cfg)
    raise ValueError(f"unknown provider {name!r}")


def load_prompt(name: str, prompts_dir: Path = PROMPTS_DIR) -> str:
    return (prompts_dir / name).read_text(encoding="utf-8").strip()


# --- request text ------------------------------------------------------------------------------

_REFERS_TO_OUTPUT = re.compile(
    r"""(?ix)
    \b(?:summari[sz]e|explain|describe|interpret|analy[sz]e|what\s+does|what\s+do|tl;?dr)\b
    .*?
    \b(?:that|this|it|the\s+(?:last\s+)?output|the\s+result|the\s+above|above|these|those)\b
    """
)
_HAS_OWN_TEXT = re.compile(r":\s*\S")  # "summarize this text: …" carries its own text


def refers_to_last_output(text: str) -> bool:
    """`summarise that`, `explain the output`, `what does this mean` — not `summarize this: …`."""
    if _HAS_OWN_TEXT.search(text):
        return False
    return bool(_REFERS_TO_OUTPUT.search(text)) and len(text.split()) <= 12


def cap(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def answer_input(
    request: str, last_output: str, cfg: AppConfig, recent: list[RecentTurn] | None = None
) -> str:
    """The user message for ask_ai: the request, the redacted output tail if referred to, then
    recent-turn summaries (context.py)."""
    message = redact_text(cap(request, cfg.generator.max_request_chars))
    limit = cfg.privacy.output_chars
    if limit and last_output.strip() and refers_to_last_output(request):
        tail = last_output.strip()[-limit:]
        message += (
            "\n\nOutput of my last command (possibly cut short; secrets masked):\n"
            f"<output>\n{redact_text(tail)}\n</output>"
        )
    if recent:
        turns = json.dumps([t.payload() for t in recent], ensure_ascii=False)
        message += (
            f"\n\nEarlier in this session (oldest first):\n<recent_turns>\n{turns}\n</recent_turns>"
        )
    return message


# --- answer clean-up ---------------------------------------------------------------------------

TOOL_CALL_START = "<|tool_call_start|>"
TOOL_CALL_END = "<|tool_call_end|>"
_SPECIAL_TOKEN_RE = re.compile(r"<\|[A-Za-z0-9_]+\|>")
_MAX_TOKEN_CHARS = 48  # longer than any `<|…|>` control token we strip


class AnswerFilter:
    """Removes model control tokens from a streamed answer, across chunk boundaries.

    Some free models answer with a raw tool call (`<|tool_call_start|>[web_search(…)]
    <|tool_call_end|>`) although they have no tools here: the whole block is dropped, and so
    is any other lone `<|name|>` token. What is left is the text meant for the user; when
    nothing is left, answer() treats it as an empty answer and tries the next provider.
    """

    def __init__(self) -> None:
        self._buf = ""
        self._in_call = False

    def feed(self, chunk: str) -> str:
        """The part of the text so far that is safe to show (may be empty)."""
        self._buf += chunk
        out: list[str] = []
        while self._buf:
            if self._in_call:
                end = self._buf.find(TOOL_CALL_END)
                if end < 0:  # still inside the call: keep only a possible start of the end tag
                    self._buf = self._buf[-(len(TOOL_CALL_END) - 1) :]
                    break
                self._buf = self._buf[end + len(TOOL_CALL_END) :]
                self._in_call = False
                continue
            start = self._buf.find("<|")
            if start < 0:
                keep = 1 if self._buf.endswith("<") else 0  # may be the start of a token
                out.append(self._buf[: len(self._buf) - keep])
                self._buf = self._buf[len(self._buf) - keep :]
                break
            out.append(self._buf[:start])
            self._buf = self._buf[start:]
            close = self._buf.find("|>", 2)
            if close < 0:
                if len(self._buf) <= _MAX_TOKEN_CHARS:
                    break  # maybe a token still arriving
                out.append("<|")  # too long to be one: ordinary text
                self._buf = self._buf[2:]
                continue
            token = self._buf[: close + 2]
            if token == TOOL_CALL_START:
                self._in_call = True
            elif not _SPECIAL_TOKEN_RE.fullmatch(token):
                out.append("<|")  # not a control token: show it, and look again after it
                self._buf = self._buf[2:]
                continue
            self._buf = self._buf[len(token) :]
        return "".join(out)

    def flush(self) -> str:
        """At the end of the stream: text held back that turned out not to be a token."""
        rest, self._buf = ("" if self._in_call else self._buf), ""
        return rest


# --- the chain ---------------------------------------------------------------------------------


class Generator:
    def __init__(self, cfg: AppConfig, providers: Mapping[str, Provider] | None = None):
        """`providers` (name → Provider) is for tests; otherwise built on first use."""
        self._cfg = cfg
        self._providers: dict[str, Provider] = dict(providers or {})
        self._injected = providers is not None
        self._lock = threading.Lock()

    def chain(self) -> list[str]:
        return provider_chain(self._cfg)

    def _provider(self, name: str) -> Provider | None:
        with self._lock:
            if name not in self._providers:
                if self._injected:
                    return None
                self._providers[name] = build_provider(name, self._cfg)
            return self._providers[name]

    def _usable(self) -> Iterator[tuple[str, Provider | None, str]]:
        for name in self.chain():
            provider = self._provider(name)
            if provider is None:
                yield name, None, "not configured"
                continue
            ok, reason = provider.available()
            yield name, (provider if ok else None), reason

    def available(self) -> tuple[bool, str]:
        """Any provider usable? Ollama may probe localhost, so call it off the GUI thread."""
        reasons = []
        for name, provider, reason in self._usable():
            if provider is not None:
                return True, name
            reasons.append(f"{name}: {reason}")
        return False, "; ".join(reasons) or "no providers configured"

    def ollama_status(self) -> tuple[bool, str] | None:
        """None when Ollama is off (never contacted); else its cached health probe (≤1/min).

        Blocking (a local HTTP probe, 1 s timeout): call from the worker pool.
        """
        if not self._cfg.ollama.enabled:
            return None
        provider = self._provider("ollama")
        return provider.available() if provider is not None else (False, "not configured")

    def cloud_ready(self) -> bool:
        """A cloud provider in the chain has its key and cloud use is allowed. No network."""
        for name in self.chain():
            if name == "ollama":
                continue
            key = CLOUD_KEYS.get(name)
            if key and cloud_available(self._cfg, key)[0]:
                return True
        return False

    def generate_command(self, ctx: GenContext, cancel: threading.Event | None = None) -> Proposal:
        """One proposal from the first provider that gives a valid answer. Raises GeneratorError."""
        system = load_prompt(COMMAND_PROMPT)
        user = json.dumps(ctx.payload(), ensure_ascii=False, indent=1)
        max_tokens = self._cfg.generator.max_tokens
        attempts: list[Attempt] = []
        for name, provider, reason in self._usable():
            if provider is None:
                attempts.append(Attempt(name, "unavailable", reason))
                continue
            for _ in range(2):  # a second try on this provider only after an invalid answer
                if cancel is not None and cancel.is_set():
                    raise GeneratorError("cancelled", attempts)
                started = time.monotonic()
                try:
                    reply = provider.complete_json(system, user, max_tokens)
                    proposal = parse_proposal(reply.text)
                except ProviderError as e:
                    attempts.append(Attempt(name, e.kind, str(e)))
                    log.info("generator %s failed: %s (%s)", name, e.kind, e)
                    if e.kind == "invalid":
                        continue
                    break
                latency_ms = round((time.monotonic() - started) * 1000)
                attempts.append(Attempt(name, "ok"))
                log.info(
                    "generator %s/%s answered in %d ms (%s)",
                    name,
                    reply.model,
                    latency_ms,
                    "cannot" if proposal.cannot else "proposal",
                )
                return Proposal(
                    command=proposal.command.strip(),
                    explanation=proposal.explanation.strip(),
                    cannot=proposal.cannot,
                    provider=name,
                    model=reply.model,
                    latency_ms=latency_ms,
                    attempts=tuple(attempts),
                )
        raise GeneratorError(failure_message(attempts), attempts)

    def answer(self, prompt: str, cancel: threading.Event | None = None) -> Iterator[AnswerEvent]:
        """Stream a text answer: a header event (provider, model), then text chunks.

        Model control tokens and raw tool-call blocks are removed (AnswerFilter). Falls back to
        the next provider only before the first visible chunk; an error after that ends
        the answer with an error event (no half answer from one model glued to another's).
        Raises GeneratorError when no provider produced anything.
        """
        system = load_prompt(ANSWER_PROMPT)
        max_tokens = self._cfg.generator.answer_max_tokens
        attempts: list[Attempt] = []
        for name, provider, reason in self._usable():
            if provider is None:
                attempts.append(Attempt(name, "unavailable", reason))
                continue
            started = False
            clean = AnswerFilter()  # drops tool-call blocks and control tokens
            model = ""
            try:
                for model, raw in provider.stream_text(system, prompt, max_tokens, cancel):
                    chunk = clean.feed(raw)
                    if not started:
                        chunk = chunk.lstrip()  # some models open with blank lines
                        if not chunk:
                            continue
                        started = True
                        log.info("generator %s/%s answering", name, model)
                        yield AnswerEvent("header", provider=name, model=model)
                    if chunk:
                        yield AnswerEvent("text", chunk, provider=name, model=model)
            except ProviderError as e:
                attempts.append(Attempt(name, e.kind, str(e)))
                log.info("generator %s failed: %s (%s)", name, e.kind, e)
                if started:
                    yield AnswerEvent("error", f"answer cut short ({e.kind})", provider=name)
                    return
                continue
            tail = clean.flush()
            if not started:
                tail = tail.lstrip()
            if tail:
                if not started:
                    started = True
                    yield AnswerEvent("header", provider=name, model=model)
                yield AnswerEvent("text", tail, provider=name, model=model)
            if started or (cancel is not None and cancel.is_set()):
                return
            # Nothing to show (also: only a tool call, which we can't run): try the next one.
            attempts.append(Attempt(name, "invalid", "empty answer"))
        raise GeneratorError(failure_message(attempts, answering=True), attempts)

    def close(self) -> None:
        with self._lock:
            for provider in self._providers.values():
                provider.close()


_KIND_TEXT = {
    "offline": "offline",
    "timeout": "timed out",
    "rate_limit": "rate limited",
    "server": "service error",
    "auth": "key rejected or no credits",
    "bad_request": "request rejected",
    "invalid": "invalid answer",
}


def failure_message(attempts: list[Attempt], answering: bool = False) -> str:
    """Part E: invalid output anywhere → the invalid-proposal message; else why each failed."""
    tried = [a for a in attempts if a.kind != "unavailable"]
    if not tried:
        ollama = [a.detail for a in attempts if a.provider == "ollama" and a.detail]
        return ollama[0] if ollama else NO_GENERATOR_MESSAGE
    if not answering and any(a.kind == "invalid" for a in tried):
        return BAD_PROPOSAL_MESSAGE
    seen: dict[str, str] = {}
    for a in attempts:
        seen[a.provider] = a.detail if a.kind == "unavailable" else _KIND_TEXT.get(a.kind, a.kind)
    return f"{UNAVAILABLE_PREFIX} — " + " · ".join(f"{p}: {why}" for p, why in seen.items())


@dataclass
class OutputTail:
    """The last `limit` characters of a command's output as plain text (ANSI removed).

    Kept by the window for "summarise that"; only ever sent capped and redacted.
    """

    limit: int
    _text: str = ""
    _parser: Any = field(default=None, repr=False)

    def reset(self) -> None:
        self._text = ""
        self._parser = None

    def feed(self, chunk: str) -> None:
        if not self.limit:
            return
        from somaari_terminal.ansi import AnsiParser

        if self._parser is None:
            self._parser = AnsiParser()
        parts = self._parser.feed_plain(chunk)
        if not parts:
            return
        joined = "\n".join(parts)
        if len(joined) >= self.limit:
            self._text = joined[-self.limit :]
        else:
            self._text = (self._text + joined)[-self.limit :]

    @property
    def text(self) -> str:
        return self._text
