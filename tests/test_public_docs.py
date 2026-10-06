"""Public-repo docs exist, stay short, and their relative links resolve."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ["README.md", "SECURITY.md", "CONTRIBUTING.md", "docs/SAFETY.md"]
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


@pytest.mark.parametrize("name", DOCS)
def test_relative_links_resolve(name):
    doc = ROOT / name
    for target in LINK.findall(doc.read_text(encoding="utf-8")):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        assert (doc.parent / target).exists(), f"{name}: broken link {target}"


def test_safety_doc_is_short_and_links_policy():
    text = (ROOT / "docs/SAFETY.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 40
    assert "security.py" in text
    assert "## Data leaving the device" in text


def test_readme_has_warranty_notice_and_safety_link():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "no warranty" in text
    assert "docs/SAFETY.md#data-leaving-the-device" in text


def test_security_policy_uses_private_reporting():
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "security/advisories/new" in text
