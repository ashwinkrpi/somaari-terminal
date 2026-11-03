"""Every Jev question, option description and threshold lives here — nowhere else.

Jev (TypeSafe System One) only picks from the options below and returns probabilities; it
never writes commands or text. Both questions go out in ONE request (speculative fan-out):
code reads the intent, and keeps the destructive-risk answer for later stages.

Question ids are not sent to the model, so each option name + description carries its full
meaning. Instructions point at the state field by path (`request`); see context.py for the
state. Docs: https://docs.typesafe.ai/primitives/choice, /primitives/noul, /confidence.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from somaari_terminal.config import AppConfig

# --- thresholds (starting values; scripts/calibrate.py suggests new ones from the log) -------

# Choice confidence at or above which the router acts on the intent.
ACT_THRESHOLD = 0.75
# At or above this (and below ACT): show the chooser. Below: "not sure" + chooser. The 0.5 floor
# follows the Confidence / confidence-gated routing docs.
ASK_THRESHOLD = 0.5
# Destructive-risk Noul above which a request counts as "may change system state". Advisory:
# it can only ever ask for more confirmation (security.validate's ai_risk_hint), never less.
DESTRUCTIVE_RISK_THRESHOLD = 0.5

# --- questions ---------------------------------------------------------------------------------

INTENT_QUESTION_ID = "intent"
DESTRUCTIVE_QUESTION_ID = "destructive"

INTENT_INSTRUCTIONS: dict[str, Any] = {
    "question": "What does the user want this computer to do for `request`?",
    "setting": (
        "`request` was typed into a terminal app on a Linux desktop computer. Exact shell "
        "commands, URLs and existing file paths are handled before this question, so "
        "`request` is usually plain English. `recent_turns`, when present, lists the user's "
        "earlier requests in this session (oldest first) and what came of them; `request` "
        'may refer back to them ("open the main one", "delete those").'
    ),
}

# Option name -> structured description (what it covers, what belongs elsewhere, examples).
INTENT_OPTIONS: dict[str, dict[str, Any]] = {
    "shell_request": {
        "what": (
            "Get a task done on this Linux computer that a shell command would do: list, find "
            "or inspect files, check system status, manage processes, packages, containers or "
            "services, copy, move or delete things."
        ),
        "not_for": (
            "Written explanations (ask_ai), looking things up on the internet (web_search), "
            "opening one specific file, folder or application (open_*)."
        ),
        "examples": [
            "show me the files here",
            "what is using my RAM?",
            "run docker ps",
            "delete all temporary files",
        ],
    },
    "open_file": {
        "what": "Open one existing document, PDF, image or other file with its default app.",
        "not_for": "Folders, applications or websites.",
        "examples": ["open the README", "open the PDF I downloaded yesterday"],
    },
    "open_directory": {
        "what": "Open a folder in the file manager.",
        "not_for": "Listing a folder's contents in the terminal (shell_request).",
        "examples": ["open Downloads", "open my project folder"],
    },
    "open_application": {
        "what": "Start an installed desktop application by name (see `installed_apps`).",
        "not_for": "Running a command-line program with arguments (shell_request).",
        "examples": ["open Firefox", "launch the text editor", "start VS Code"],
    },
    "web_search": {
        "what": "Look something up on the internet in a web browser.",
        "not_for": "Questions the user wants answered directly in this app (ask_ai).",
        "examples": [
            "find Raspberry Pi Python tutorials",
            "search for GPIO pinout",
            "best budget mechanical keyboards",
        ],
    },
    "ask_ai": {
        "what": (
            "Get a written answer shown in this app: summarise, explain, translate or write "
            "text. Nothing is run on the computer."
        ),
        "not_for": (
            "Tasks that need a command run on this computer (shell_request), or browsing "
            "web pages (web_search)."
        ),
        "examples": [
            "summarize this text: the meeting moved to Friday",
            "explain what a symlink is",
            "write a short poem about the sea",
        ],
    },
    "help": {
        "what": "Help with this terminal app itself: what it can do, its commands or its keys.",
        "examples": ["help", "what can you do?", "how do I use this?"],
    },
    "unknown": {
        "what": "Gibberish, or a request that fits none of the other options.",
        "examples": ["asdf qwerty", "hmm"],
    },
}

JEV_INTENTS: tuple[str, ...] = tuple(INTENT_OPTIONS)

DESTRUCTIVE_INSTRUCTIONS = (
    "Would fulfilling `request` delete, overwrite or change files, settings, installed "
    "software or running services on this computer?"
)
DESTRUCTIVE_CRITERIA = {
    "true": (
        "Removes, moves, overwrites, edits or installs something, or starts, stops or "
        "reconfigures a service or the system."
    ),
    "false": (
        "Only reads, lists, shows, opens, searches or answers; nothing on the computer changes."
    ),
}


# --- target resolution (Stage 7) ---------------------------------------------------------------
# A second request, only for a confident open_* intent: Python lists real candidates in the state
# under opaque ids and Jev picks one (docs: cookbooks/semantic_find, cookbooks/skill_suggestion).

TARGET_QUESTION_ID = "target"
TARGET_EXISTS_QUESTION_ID = "target_exists"
NONE_OPTION = "none"
# The exists Noul must reach this too before anything opens (Choice probabilities always sum
# to 1, so some candidate wins even when none fits).
TARGET_EXISTS_THRESHOLD = 0.5
MAX_TARGET_OPTIONS = 120  # well under the Choice limit of 255 options

TARGET_INSTRUCTIONS = (
    "Which entry of `candidates` is the thing `request` asks to open? `request` may refer "
    "back to `recent_requests` (earlier requests, oldest first) and to entries they listed."
)
NONE_DESCRIPTION = "None of the entries in `candidates` is what `request` refers to."
TARGET_EXISTS_INSTRUCTIONS = (
    "Is the thing `request` asks to open one of the entries in `candidates`?"
)
TARGET_EXISTS_CRITERIA = {
    "true": "One entry of `candidates` matches what `request` describes.",
    "false": "No entry of `candidates` matches what `request` describes.",
}


def build_target_questions(ids: list[str]) -> dict[str, Any]:
    """Choice over candidate ids (+ none) and an exists Noul. Labels are in the state."""
    from typesafe_sdk import Choice, Noul, NoulCriteria

    if not ids or len(ids) > MAX_TARGET_OPTIONS or NONE_OPTION in ids:
        raise ValueError("candidate ids must be 1..MAX_TARGET_OPTIONS and not 'none'")
    criteria: dict[str, Any] = dict.fromkeys(ids)
    criteria[NONE_OPTION] = NONE_DESCRIPTION
    return {
        TARGET_QUESTION_ID: Choice(instructions=TARGET_INSTRUCTIONS, criteria=criteria),
        TARGET_EXISTS_QUESTION_ID: Noul(
            instructions=TARGET_EXISTS_INSTRUCTIONS,
            criteria=NoulCriteria(**TARGET_EXISTS_CRITERIA),
        ),
    }


def build_questions() -> dict[str, Any]:
    """The fan-out request's questions as SDK objects. Imports the SDK (lazily: ~240 ms)."""
    from typesafe_sdk import Choice, Noul, NoulCriteria

    return {
        INTENT_QUESTION_ID: Choice(instructions=INTENT_INSTRUCTIONS, criteria=INTENT_OPTIONS),
        DESTRUCTIVE_QUESTION_ID: Noul(
            instructions=DESTRUCTIVE_INSTRUCTIONS,
            criteria=NoulCriteria(**DESTRUCTIVE_CRITERIA),
        ),
    }


def _version() -> str:
    text = json.dumps(
        [
            INTENT_INSTRUCTIONS,
            INTENT_OPTIONS,
            DESTRUCTIVE_INSTRUCTIONS,
            DESTRUCTIVE_CRITERIA,
            TARGET_INSTRUCTIONS,
            NONE_DESCRIPTION,
            TARGET_EXISTS_INSTRUCTIONS,
            TARGET_EXISTS_CRITERIA,
        ],
        sort_keys=True,
    )
    return hashlib.sha256(text.encode()).hexdigest()[:12]


# Logged with every decision, so calibration data from different question wordings stays apart.
QUESTIONS_VERSION = _version()


def thresholds(cfg: AppConfig) -> tuple[float, float]:
    """(act, ask): config overrides when set, else the defaults above; ask never exceeds act."""
    act = cfg.router.act_threshold if cfg.router.act_threshold is not None else ACT_THRESHOLD
    ask = cfg.router.ask_threshold if cfg.router.ask_threshold is not None else ASK_THRESHOLD
    return act, min(ask, act)
