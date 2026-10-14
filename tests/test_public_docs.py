"""Public-repo docs exist, stay short, and their relative links resolve."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = [
    "README.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "docs/SAFETY.md",
    "docs/GUIDE.md",
    "docs/KEYBOARD-SHORTCUTS.md",
]
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")
IMG = re.compile(r'<img src="([^"]+)"')


@pytest.mark.parametrize("name", DOCS)
def test_relative_links_resolve(name):
    doc = ROOT / name
    for target in LINK.findall(doc.read_text(encoding="utf-8")):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        assert (doc.parent / target).exists(), f"{name}: broken link {target}"


@pytest.mark.parametrize("name", DOCS)
def test_images_resolve(name):
    doc = ROOT / name
    for src in IMG.findall(doc.read_text(encoding="utf-8")):
        assert (doc.parent / src).is_file(), f"{name}: missing image {src}"


def test_guide_has_screenshots():
    guide = (ROOT / "docs/GUIDE.md").read_text(encoding="utf-8")
    shots = [s for s in IMG.findall(guide) if s.endswith(".png")]
    assert len(shots) >= 8
    assert "scripts/screenshots.py" in guide


def test_safety_doc_is_short_and_links_policy():
    text = (ROOT / "docs/SAFETY.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 40
    assert "security.py" in text
    assert "## Data leaving the device" in text


def test_readme_has_warranty_notice_and_safety_link():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "no warranty" in text
    assert "docs/SAFETY.md#data-leaving-the-device" in text


def test_guide_owns_user_docs_and_readme_links_to_it():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs/GUIDE.md").read_text(encoding="utf-8")
    for section in ("## 🚀 Installation", "## ⚙️ Configuration", "## 🧭 Using the app"):
        assert section in guide
    assert "## 🩺 Troubleshooting" in guide
    assert "docs/GUIDE.md" in readme
    # Moved to the guide: keep one copy so the two can't drift apart.
    assert "## 🩺 Troubleshooting" not in readme
    assert "## ⚙️ Configuration" not in readme


def test_security_policy_uses_private_reporting():
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "security/advisories/new" in text
