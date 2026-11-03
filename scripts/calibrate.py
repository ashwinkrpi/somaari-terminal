#!/usr/bin/env python3
"""Calibrate Jev's act/ask thresholds from the decision log and a hand-labelled CSV.

Reads jev-decisions.jsonl (plus its rotated .1, .2, … files) from the app's log folder, joins
the intent decisions with a CSV you label (`input,correct_intent`), reports how often Jev's
intent was right at each confidence, and suggests `router.act_threshold` /
`router.ask_threshold`. It only prints: it never edits config, and it makes no network calls.

    .venv/bin/python scripts/calibrate.py --template labels.csv   # logged inputs, to label
    .venv/bin/python scripts/calibrate.py labels.csv              # report + suggestions

Labels must be one of the intent options in src/somaari_terminal/ai/jev_questions.py. Rows with an
empty correct_intent are skipped, so a half-labelled template works. Inputs are matched the
way the log stores them (redacted, first 500 characters); when an input was logged more than
once, its latest decision counts. Only decisions made with the current question wording
(questions_version) are used unless --all-versions is given.

Suggestions (never below --floor, default 0.5): act = the lowest threshold at which Jev's
pick is right at least --target of the time over at least --min-support labelled requests;
ask = the lowest threshold at which Jev's top pick in the chooser band [ask, act) is still
right at least --ask-precision of the time. Below ask the app says "not sure" before the chooser.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from somaari_terminal.ai.decision_log import FILENAME, MAX_INPUT_CHARS
from somaari_terminal.ai.jev_questions import (
    ASK_THRESHOLD,
    JEV_INTENTS,
    QUESTIONS_VERSION,
    thresholds,
)
from somaari_terminal.config import ConfigError, app_paths, get_config
from somaari_terminal.redact import redact_text

GRID = [round(0.30 + i * 0.01, 2) for i in range(70)]  # 0.30 … 0.99
BINS = [(0.0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.01)]
MIN_SAMPLES_WARNING = 50


@dataclass(frozen=True)
class Decision:
    input: str
    answer: str
    confidence: float
    probabilities: dict[str, float]
    ts: str = ""


@dataclass(frozen=True)
class Sample:
    input: str
    answer: str
    correct: str
    confidence: float
    probabilities: dict[str, float]

    @property
    def right(self) -> bool:
        return self.answer == self.correct

    def rank_of_correct(self) -> int:
        """1 = Jev's top pick; the chooser ranks its options by these probabilities."""
        ranked = sorted(self.probabilities, key=lambda k: -self.probabilities[k])
        return ranked.index(self.correct) + 1 if self.correct in ranked else len(ranked) + 1


# --- reading -----------------------------------------------------------------------------------


def input_key(text: str) -> str:
    """How decision_log.record stores the request text (the router logs it stripped)."""
    return redact_text(text.strip())[:MAX_INPUT_CHARS]


def log_files(path: Path) -> list[Path]:
    """The log and its rotated copies, oldest first (RotatingFileHandler: .1 is the newest)."""
    rotated = []
    for p in path.parent.glob(path.name + ".*"):
        suffix = p.name[len(path.name) + 1 :]
        if suffix.isdigit():
            rotated.append((int(suffix), p))
    files = [p for _, p in sorted(rotated, reverse=True)]
    if path.exists():
        files.append(path)
    return files


def read_decisions(
    paths: Iterable[Path], version: str | None = QUESTIONS_VERSION
) -> tuple[list[Decision], Counter]:
    """Intent decisions in log order. `version` None keeps every question wording."""
    found: list[Decision] = []
    skipped: Counter = Counter()
    for path in paths:
        with path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    skipped["unreadable line"] += 1
                    continue
                if not isinstance(entry, dict) or entry.get("kind") != "intent":
                    continue
                if entry.get("error") or "answer" not in entry:
                    skipped["Jev error"] += 1
                    continue
                if version is not None and entry.get("questions_version") != version:
                    skipped["other questions_version"] += 1
                    continue
                try:
                    found.append(
                        Decision(
                            input=str(entry["input"]),
                            answer=str(entry["answer"]),
                            confidence=float(entry["confidence"]),
                            probabilities={
                                str(k): float(v)
                                for k, v in (entry.get("probabilities") or {}).items()
                            },
                            ts=str(entry.get("ts", "")),
                        )
                    )
                except (KeyError, TypeError, ValueError):
                    skipped["incomplete entry"] += 1
    return found, skipped


def read_labels(path: Path) -> tuple[dict[str, str], list[str]]:
    """{input key: correct intent} and a list of problems (bad rows are skipped)."""
    labels: dict[str, str] = {}
    problems: list[str] = []
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or not {"input", "correct_intent"} <= set(reader.fieldnames):
            raise ValueError(f"{path}: needs the columns input,correct_intent")
        for n, row in enumerate(reader, start=2):
            text = (row.get("input") or "").strip()
            label = (row.get("correct_intent") or "").strip()
            if not text or not label:
                continue
            if label not in JEV_INTENTS:
                problems.append(f"line {n}: unknown intent {label!r}")
                continue
            key = input_key(text)
            if key in labels and labels[key] != label:
                problems.append(f"line {n}: {text!r} labelled twice; keeping {label!r}")
            labels[key] = label
    return labels, problems


def join(decisions: Sequence[Decision], labels: dict[str, str]) -> list[Sample]:
    """One sample per labelled input: its latest logged decision."""
    latest = {d.input: d for d in decisions}  # log order: later entries win
    return [
        Sample(key, d.answer, labels[key], d.confidence, d.probabilities)
        for key, d in latest.items()
        if key in labels
    ]


# --- analysis ----------------------------------------------------------------------------------


def accuracy(samples: Sequence[Sample]) -> float | None:
    return sum(s.right for s in samples) / len(samples) if samples else None


def suggest_act(
    samples: Sequence[Sample], target: float, min_support: int, floor: float = ASK_THRESHOLD
) -> float | None:
    """Lowest threshold ≥ floor where acting is right ≥ target over ≥ min_support requests."""
    for t in [g for g in GRID if g >= floor]:
        acted = [s for s in samples if s.confidence >= t]
        if len(acted) < min_support:
            return None  # higher thresholds only have fewer samples
        if accuracy(acted) >= target:
            return t
    return None


def suggest_ask(
    samples: Sequence[Sample], act: float, precision: float, min_support: int, floor: float
) -> float | None:
    """Lowest threshold ≥ floor where Jev's top pick in [ask, act) is right ≥ precision."""
    for t in [g for g in GRID if floor <= g < act]:
        band = [s for s in samples if t <= s.confidence < act]
        if len(band) >= min_support and accuracy(band) >= precision:
            return t
    return None


def pct(x: float | None) -> str:
    return "  –  " if x is None else f"{x:5.0%}"


def gate_summary(samples: Sequence[Sample], act: float, ask: float) -> list[str]:
    acted = [s for s in samples if s.confidence >= act]
    band = [s for s in samples if ask <= s.confidence < act]
    unsure = [s for s in samples if s.confidence < ask]
    below = band + unsure
    top3 = sum(s.rank_of_correct() <= 3 for s in below) / len(below) if below else None
    n = len(samples)
    return [
        f"  act    (≥ {act:.2f}): {len(acted):4d} ({len(acted) / n:4.0%})"
        f"  right {pct(accuracy(acted))}",
        f"  choose ({ask:.2f}–{act:.2f}): {len(band):4d} ({len(band) / n:4.0%})"
        f"  top pick right {pct(accuracy(band))}",
        f"  unsure (< {ask:.2f}): {len(unsure):4d} ({len(unsure) / n:4.0%})"
        f"  top pick right {pct(accuracy(unsure))}",
        f"  below act: right intent in the chooser's first 3 options {pct(top3)}",
    ]


def report(
    samples: Sequence[Sample],
    act: float,
    ask: float,
    target: float,
    ask_precision: float,
    min_support: int,
    floor: float,
) -> list[str]:
    lines = [f"labelled decisions: {len(samples)}   overall accuracy: {pct(accuracy(samples))}"]
    if len(samples) < MIN_SAMPLES_WARNING:
        lines.append(
            f"  (fewer than {MIN_SAMPLES_WARNING}: treat the numbers as a rough guide; label more)"
        )

    lines += ["", "by correct intent:        n   Jev right"]
    for intent in JEV_INTENTS:
        group = [s for s in samples if s.correct == intent]
        if group:
            lines.append(f"  {intent:<18} {len(group):5d}   {pct(accuracy(group))}")

    confusions = Counter((s.correct, s.answer) for s in samples if not s.right)
    if confusions:
        lines += ["", "most common mistakes (correct → Jev said):"]
        lines += [f"  {c} → {a}: {n}" for (c, a), n in confusions.most_common(8)]

    lines += ["", "by confidence:             n   Jev right"]
    for lo, hi in BINS:
        group = [s for s in samples if lo <= s.confidence < hi]
        label = f"{lo:.1f}–{min(hi, 1.0):.1f}"
        lines.append(f"  {label:<18} {len(group):5d}   {pct(accuracy(group))}")

    lines += ["", f"current thresholds: act {act:.2f}, ask {ask:.2f}"]
    lines += gate_summary(samples, act, ask)

    wrong = [s for s in samples if s.confidence >= act and not s.right]
    if wrong:
        lines += ["", "confident but wrong (would have acted):"]
        for s in sorted(wrong, key=lambda s: -s.confidence)[:10]:
            lines.append(f"  {s.confidence:.2f} {s.answer} (should be {s.correct}): {s.input!r}")

    new_act = suggest_act(samples, target, min_support, floor)
    lines += ["", f"suggestion (act: right ≥ {target:.0%} over ≥ {min_support} requests):"]
    if new_act is None:
        lines.append(
            f"  act: no threshold reaches {target:.0%} with enough data — keep {act:.2f} "
            "and label more requests"
        )
        new_act = act
    else:
        lines.append(f"  act: {new_act:.2f}")
    new_ask = suggest_ask(samples, new_act, ask_precision, min_support, floor)
    if new_ask is None:
        keep = min(ask, new_act)
        lines.append(
            f"  ask: not enough labelled requests between {floor:.2f} and {new_act:.2f} "
            f"whose top pick is right ≥ {ask_precision:.0%} — keep {keep:.2f}"
        )
        new_ask = keep
    else:
        lines.append(f"  ask: {new_ask:.2f}")
    lines += ["", "with these, on the same data:"]
    lines += gate_summary(samples, new_act, new_ask)
    lines += [
        "",
        "To use them, set in ~/.config/somaari-terminal/config.yaml (or in Settings):",
        "  router:",
        f"    act_threshold: {new_act:.2f}",
        f"    ask_threshold: {new_ask:.2f}",
        "This script changes nothing itself.",
    ]
    return lines


# --- template ----------------------------------------------------------------------------------


def write_template(decisions: Sequence[Decision], path: Path) -> int:
    """Unique logged inputs (newest first) with an empty correct_intent column."""
    if path.exists():
        raise FileExistsError(f"{path} exists; not overwriting it")
    seen: dict[str, None] = {}
    for d in reversed(decisions):
        seen.setdefault(d.input, None)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["input", "correct_intent"])
        for text in seen:
            writer.writerow([text, ""])
    return len(seen)


# --- main --------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("labels", nargs="?", type=Path, help="CSV with input,correct_intent")
    parser.add_argument("--template", type=Path, help="write logged inputs to this CSV to label")
    parser.add_argument("--log", type=Path, help=f"decision log (default: the app's {FILENAME})")
    parser.add_argument(
        "--all-versions", action="store_true", help="include decisions from older question wording"
    )
    parser.add_argument("--target", type=float, default=0.95, help="act precision (0.95)")
    parser.add_argument(
        "--ask-precision", type=float, default=0.5, help="chooser-band top-pick accuracy (0.5)"
    )
    parser.add_argument("--min-support", type=int, default=10, help="fewest requests (10)")
    parser.add_argument("--floor", type=float, default=ASK_THRESHOLD, help="lowest ask (0.5)")
    args = parser.parse_args(argv)
    if (args.labels is None) == (args.template is None):
        parser.error("give a labels CSV, or --template FILE")

    log_path = args.log or app_paths().log_dir / FILENAME
    paths = log_files(log_path)
    if not paths:
        print(f"no decision log at {log_path} (is jev.log_decisions on?)", file=sys.stderr)
        return 1
    decisions, skipped = read_decisions(paths, None if args.all_versions else QUESTIONS_VERSION)
    note = ", ".join(f"{n} {why}" for why, n in skipped.items())
    print(
        f"log: {len(decisions)} intent decisions from {len(paths)} file(s)"
        + (f"; skipped {note}" if note else "")
    )

    if not decisions and skipped["other questions_version"]:
        print("  all were made with older question wording; --all-versions includes them")

    if args.template is not None:
        try:
            n = write_template(decisions, args.template)
        except FileExistsError as e:
            print(e, file=sys.stderr)
            return 1
        print(f"wrote {n} inputs to {args.template}; fill in correct_intent with one of:")
        print("  " + ", ".join(JEV_INTENTS))
        return 0

    try:
        labels, problems = read_labels(args.labels)
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1
    for p in problems:
        print(f"labels: {p}", file=sys.stderr)
    samples = join(decisions, labels)
    if not samples:
        print("no labelled input matches a logged decision", file=sys.stderr)
        return 1
    if len(samples) < len(labels):
        print(f"labels: {len(labels) - len(samples)} labelled inputs are not in the log")
    try:
        act, ask = thresholds(get_config())
    except ConfigError as e:
        print(f"config: {e}; using the built-in thresholds", file=sys.stderr)
        from somaari_terminal.config import AppConfig

        act, ask = thresholds(AppConfig())
    print()
    lines = report(samples, act, ask, args.target, args.ask_precision, args.min_support, args.floor)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
