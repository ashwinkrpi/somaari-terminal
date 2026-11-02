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


def test_ci_matches_the_install_layout():
    # install.sh requires xdg-open, and run.sh / tests/test_scripts.py need the venv at <repo>/.venv
    job = _load(GH / "workflows/ci.yml")["jobs"]["test"]
    runs = " ".join(step.get("run", "") for step in job["steps"])
    assert "xdg-utils" in runs
    assert "python -m venv .venv" in runs
    assert ".venv/bin/pytest" in runs and ".venv/bin/ruff check" in runs


def test_audit_checks_runtime_deps_weekly_and_least_privilege():
    text = (GH / "workflows/audit.yml").read_text(encoding="utf-8")
    audit = _load(GH / "workflows/audit.yml")
    triggers = audit[True]
    assert {"push", "pull_request", "schedule"} <= set(triggers)
    assert audit["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in text and "secrets." not in text
    steps = audit["jobs"]["pip-audit"]["steps"]
    runs = " ".join(step.get("run", "") for step in steps)
    # Runtime deps only, with the stale setuptools from Python 3.11's venv upgraded first
    assert ".venv/bin/pip install ." in runs and '".[dev]"' not in runs
    assert "--upgrade pip setuptools" in runs
    assert "pip-audit" in runs and "--strict" not in runs  # our own package is not on PyPI
    audit_step = next(s for s in steps if s.get("name") == "pip-audit")
    assert audit_step["env"]["PIPAPI_PYTHON_LOCATION"].endswith("/.venv/bin/python")


def test_dependabot_covers_pip_and_actions_monthly():
    updates = _load(GH / "dependabot.yml")["updates"]
    assert {u["package-ecosystem"] for u in updates} == {"pip", "github-actions"}
    assert all(u["schedule"]["interval"] == "monthly" for u in updates)


def test_dependabot_never_proposes_pyside6_past_the_glibc_cap():
    pip = next(
        u for u in _load(GH / "dependabot.yml")["updates"] if u["package-ecosystem"] == "pip"
    )
    rules = {r["dependency-name"]: r["versions"] for r in pip["ignore"]}
    assert rules["pyside6-essentials"] == [">=6.9"]


def test_bug_report_asks_for_pi_os_and_debug_info():
    ids = {item.get("id") for item in _load(GH / "ISSUE_TEMPLATE/bug_report.yml")["body"]}
    assert {"debug-info", "pi-model", "os"} <= ids


def test_pages_deploys_site_with_minimal_permissions():
    text = (GH / "workflows/pages.yml").read_text(encoding="utf-8")
    pages = _load(GH / "workflows/pages.yml")
    push = pages[True]["push"]
    assert push["branches"] == ["main"] and push["paths"] == ["site/**"]
    assert pages["permissions"] == {"contents": "read"}
    job = pages["jobs"]["deploy"]
    assert job["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    uses = [step.get("uses", "") for step in job["steps"]]
    assert any(u.startswith("actions/upload-pages-artifact@") for u in uses)
    assert any(u.startswith("actions/deploy-pages@") for u in uses)
    upload = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-pages"))
    assert upload["with"]["path"] == "site"
    assert "pull_request_target" not in text and "secrets." not in text


def test_site_page_is_self_contained():
    html = (ROOT / "site/index.html").read_text(encoding="utf-8")
    for needle in ("./install.sh", "git clone", "TYPESAFE_API_KEY", "SAFETY.md", "/releases"):
        assert needle in html
    assert "<script" not in html  # static page, no build step or third-party JS
    assert (ROOT / "site/icon.svg").is_file()


def test_site_screenshot_is_shipped_with_the_page():
    # Pages uploads only site/, so the image must live there (not docs/images/).
    html = (ROOT / "site/index.html").read_text(encoding="utf-8")
    assert "TODO: screenshot" not in html
    assert 'src="overview.png"' in html
    png = (ROOT / "site/overview.png").read_bytes()
    assert png.startswith(b"\x89PNG")
