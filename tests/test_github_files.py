"""GitHub workflow and template files parse and keep CI least-privilege."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GH = ROOT / ".github"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", sorted(GH.rglob("*.yml")), ids=lambda p: p.name)
def test_yaml_parses(path):
    assert isinstance(_load(path), dict)


def test_ci_is_least_privilege_and_secret_free():
    text = (GH / "workflows/ci.yml").read_text(encoding="utf-8")
    ci = _load(GH / "workflows/ci.yml")
    triggers = ci[True]  # PyYAML reads the bare key `on` as boolean True
    assert set(triggers) == {"push", "pull_request"}
    assert ci["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in text
    assert "secrets." not in text
    job = ci["jobs"]["test"]
    assert job["runs-on"] == "ubuntu-24.04-arm"
    runs = " ".join(step.get("run", "") for step in job["steps"])
    assert "ruff check" in runs and "pytest" in runs
    assert any(step.get("env", {}).get("QT_QPA_PLATFORM") == "offscreen" for step in job["steps"])


def test_dependabot_covers_pip_and_actions_monthly():
    updates = _load(GH / "dependabot.yml")["updates"]
    assert {u["package-ecosystem"] for u in updates} == {"pip", "github-actions"}
    assert all(u["schedule"]["interval"] == "monthly" for u in updates)


def test_bug_report_asks_for_pi_os_and_version():
    ids = {item.get("id") for item in _load(GH / "ISSUE_TEMPLATE/bug_report.yml")["body"]}
    assert {"version", "pi-model", "os"} <= ids
