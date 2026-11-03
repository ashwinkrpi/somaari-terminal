"""scripts/calibrate.py: log + labels → accuracy report and threshold suggestions (prints only)."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest

from somaari_terminal.ai import decision_log
from somaari_terminal.ai.jev_questions import JEV_INTENTS, QUESTIONS_VERSION
from somaari_terminal.config import AppConfig, app_paths

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
try:
    import calibrate
finally:
    sys.path.remove(str(REPO / "scripts"))


def probs(winner: str, p: float, second: str | None = None) -> dict[str, float]:
    rest = [i for i in JEV_INTENTS if i != winner]
    out = dict.fromkeys(rest, 0.0)
    out[winner] = p
    if second:
        out[second] = 1.0 - p
    else:
        for i in rest:
            out[i] = (1.0 - p) / len(rest)
    return out


def entry(text, answer, confidence, version=QUESTIONS_VERSION, **extra):
    return {
        "ts": "2026-09-29T10:00:00.000+00:00",
        "input": text,
        "kind": "intent",
        "questions_version": version,
        "answer": answer,
        "confidence": confidence,
        "probabilities": probs(answer, confidence, extra.pop("second", None)),
        **extra,
    }


def write_log(path: Path, entries) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return path


def write_labels(path: Path, rows) -> Path:
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["input", "correct_intent"])
        w.writerows(rows)
    return path


# --- reading -----------------------------------------------------------------------------------


def test_reads_what_the_app_logs(tmp_path):
    """Round trip through the real decision_log.record, so the formats stay in step."""
    log_dir = tmp_path / "logs"
    decision_log.setup_decision_log(AppConfig(), log_dir)
    decision_log.record(
        "  show me the files  ",
        kind="intent",
        questions_version=QUESTIONS_VERSION,
        answer="shell_request",
        confidence=0.91,
        probabilities=probs("shell_request", 0.91),
    )
    decision_log.record("x", kind="target", answer="c01", confidence=0.9)
    decision_log.record("y", kind="intent", questions_version=QUESTIONS_VERSION, error="bad")
    decision_log.close_decision_log()

    decisions, skipped = calibrate.read_decisions(
        calibrate.log_files(log_dir / "jev-decisions.jsonl")
    )
    assert [(d.input, d.answer, d.confidence) for d in decisions] == [
        ("  show me the files  ", "shell_request", 0.91)
    ]
    assert skipped == {"Jev error": 1}


def test_input_key_matches_the_logged_text():
    # The router logs text already stripped; the CSV may have stray spaces.
    assert calibrate.input_key("  open the README ") == "open the README"
    secret = "key sk-ant-api03-" + "a" * 40
    assert "a" * 40 not in calibrate.input_key(secret)  # redacted like the log
    assert len(calibrate.input_key("x" * 900)) == decision_log.MAX_INPUT_CHARS


def test_rotated_logs_oldest_first(tmp_path):
    base = tmp_path / "jev-decisions.jsonl"
    for name in ("jev-decisions.jsonl.2", "jev-decisions.jsonl.1", "jev-decisions.jsonl"):
        (tmp_path / name).write_text("")
    (tmp_path / "jev-decisions.jsonl.bak").write_text("")
    assert [p.name for p in calibrate.log_files(base)] == [
        "jev-decisions.jsonl.2",
        "jev-decisions.jsonl.1",
        "jev-decisions.jsonl",
    ]


def test_other_question_versions_and_junk_skipped(tmp_path):
    log = write_log(
        tmp_path / "d.jsonl",
        [entry("a", "web_search", 0.9), entry("b", "web_search", 0.9, version="old")],
    )
    with log.open("a") as f:
        f.write("not json\n")
    decisions, skipped = calibrate.read_decisions([log])
    assert [d.input for d in decisions] == ["a"]
    assert skipped == {"other questions_version": 1, "unreadable line": 1}
    everything, _ = calibrate.read_decisions([log], version=None)
    assert [d.input for d in everything] == ["a", "b"]


def test_labels(tmp_path):
    path = write_labels(
        tmp_path / "l.csv",
        [
            ["open the README", "open_file"],
            ["unlabelled yet", ""],
            ["bad", "open_the_pod_bay_doors"],
            [" open the README", "open_file"],
        ],
    )
    labels, problems = calibrate.read_labels(path)
    assert labels == {"open the README": "open_file"}
    assert problems == ["line 4: unknown intent 'open_the_pod_bay_doors'"]


def test_labels_need_both_columns(tmp_path):
    path = tmp_path / "l.csv"
    path.write_text("text,label\na,b\n")
    with pytest.raises(ValueError, match="input,correct_intent"):
        calibrate.read_labels(path)


def test_latest_decision_per_input_counts():
    decisions = [
        calibrate.Decision("a", "web_search", 0.6, probs("web_search", 0.6)),
        calibrate.Decision("a", "shell_request", 0.9, probs("shell_request", 0.9)),
        calibrate.Decision("b", "help", 0.9, probs("help", 0.9)),
    ]
    samples = calibrate.join(decisions, {"a": "shell_request"})
    assert [(s.input, s.answer, s.right) for s in samples] == [("a", "shell_request", True)]


# --- suggestions -------------------------------------------------------------------------------


def samples_from(spec):
    """spec: (confidence, right?) pairs → samples (wrong ones answer web_search for shell)."""
    out = []
    for i, (conf, right) in enumerate(spec):
        answer = "shell_request" if right else "web_search"
        out.append(calibrate.Sample(f"r{i}", answer, "shell_request", conf, probs(answer, conf)))
    return out


def test_suggest_act_lowest_threshold_meeting_the_target():
    # Right from 0.80 up; wrong in the 0.60s.
    spec = [(0.95, True)] * 20 + [(0.85, True)] * 10 + [(0.80, True)] * 5 + [(0.65, False)] * 10
    samples = samples_from(spec)
    assert calibrate.suggest_act(samples, target=0.95, min_support=10) == 0.66
    # Never below the floor, even when everything above it is right.
    right = samples_from([(0.35, True)] * 20)
    assert calibrate.suggest_act(right, target=0.95, min_support=10) is None
    assert calibrate.suggest_act(right, 0.95, 10, floor=0.3) == 0.3
    # Needing more support than exists: no suggestion.
    assert calibrate.suggest_act(samples, target=0.95, min_support=100) is None


def test_suggest_act_none_when_never_precise_enough():
    samples = samples_from([(0.95, True), (0.95, False)] * 10)
    assert calibrate.suggest_act(samples, target=0.95, min_support=5) is None


def test_suggest_ask_band_below_act():
    spec = [(0.9, True)] * 10 + [(0.7, True)] * 6 + [(0.7, False)] * 4 + [(0.55, False)] * 10
    samples = samples_from(spec)
    assert calibrate.suggest_ask(samples, act=0.8, precision=0.5, min_support=10, floor=0.5) == 0.56
    assert calibrate.suggest_ask(samples, act=0.8, precision=0.9, min_support=10, floor=0.5) is None


def test_rank_of_correct():
    s = calibrate.Sample(
        "x", "web_search", "ask_ai", 0.6, probs("web_search", 0.6, second="ask_ai")
    )
    assert not s.right and s.rank_of_correct() == 2


def test_report_mentions_the_essentials():
    spec = [(0.95, True)] * 30 + [(0.8, False)] * 3 + [(0.6, True)] * 12
    lines = "\n".join(calibrate.report(samples_from(spec), 0.75, 0.5, 0.95, 0.5, 10, 0.5))
    assert "labelled decisions: 45" in lines
    assert "fewer than 50" in lines
    assert "shell_request → web_search: 3" in lines
    assert "confident but wrong" in lines and "'r30'" in lines
    assert "act_threshold: 0.81" in lines
    assert "This script changes nothing itself." in lines


# --- main --------------------------------------------------------------------------------------


def test_main_report(tmp_path, capsys, user_config_file):
    user_config_file.write_text("router:\n  act_threshold: 0.8\n")
    before = user_config_file.read_text()
    log = write_log(
        app_paths().log_dir / "jev-decisions.jsonl",
        [entry(f"list files {i}", "shell_request", 0.9) for i in range(12)]
        + [entry("pi cases", "web_search", 0.55)],
    )
    rows = [[f"list files {i}", "shell_request"] for i in range(12)] + [["pi cases", "ask_ai"]]
    labels = write_labels(tmp_path / "labels.csv", rows + [["never logged", "help"]])
    assert calibrate.main([str(labels)]) == 0
    out = capsys.readouterr().out
    assert "log: 13 intent decisions from 1 file(s)" in out
    assert "1 labelled inputs are not in the log" in out
    assert "current thresholds: act 0.80, ask 0.50" in out  # from the user's config
    assert "act_threshold: 0.56" in out  # just above the one wrong decision (0.55)
    assert user_config_file.read_text() == before  # prints only
    assert log.exists()


def test_main_template(tmp_path, capsys):
    write_log(
        app_paths().log_dir / "jev-decisions.jsonl",
        [entry("a", "help", 0.9), entry("b", "help", 0.9), entry("a", "help", 0.9)],
    )
    out_csv = tmp_path / "t.csv"
    assert calibrate.main(["--template", str(out_csv)]) == 0
    assert out_csv.read_text().splitlines() == ["input,correct_intent", "a,", "b,"]
    assert "wrote 2 inputs" in capsys.readouterr().out
    assert calibrate.main(["--template", str(out_csv)]) == 1  # never overwrites


def test_main_without_a_log(tmp_path, capsys):
    assert calibrate.main([str(tmp_path / "labels.csv")]) == 1
    assert "no decision log" in capsys.readouterr().err


def test_main_needs_labels_or_template(capsys):
    with pytest.raises(SystemExit):
        calibrate.main([])
