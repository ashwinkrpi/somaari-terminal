"""The generator prompts carry the rules the Stage 8 spec requires (for the LLM, not for Jev)."""

from __future__ import annotations

from somaari_terminal.ai.generator import ANSWER_PROMPT, COMMAND_PROMPT, load_prompt


def test_command_prompt_rules():
    text = load_prompt(COMMAND_PROMPT)
    lowered = text.lower()
    assert '{"command": "<one bash command line>", "explanation": "<one short sentence>"}' in text
    assert "exactly one json object" in lowered
    for phrase in (
        "raspberry pi os",
        "bash",
        "non-interactive",
        "prefer read-only",
        "never use sudo",
        "explicitly asks",
        "never invent file or folder names",
        "relative globs",
        'starts with "cannot"',
        "refer to it as `.`",
    ):
        assert phrase in lowered, phrase


def test_answer_prompt_never_claims_to_run_things():
    lowered = load_prompt(ANSWER_PROMPT).lower()
    assert "never claim you ran" in lowered
    assert "nothing you write will be run" in lowered
