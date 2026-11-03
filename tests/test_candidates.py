import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from somaari_terminal import candidates as cands
from somaari_terminal.config import AppConfig
from somaari_terminal.openers import AppRegistry

NOW = datetime(2026, 9, 28, 15, 0).timestamp()
DAY = 86400


def touch(path: Path, age_s: float = 3600, size: int = 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (NOW - age_s, NOW - age_s))
    return path


def mkdir(path: Path, age_s: float = 3600) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.utime(path, (NOW - age_s, NOW - age_s))
    return path


@pytest.fixture
def home(isolated_home):
    return isolated_home


@pytest.fixture
def project(home):
    p = mkdir(home / "code" / "proj")
    touch(p / "README.md")
    touch(p / "main.py")
    touch(p / "report.pdf", age_s=2 * DAY)
    touch(p / ".env.local")
    mkdir(p / "docs")
    touch(p / "docs" / "guide.md")
    mkdir(p / ".git")
    return p


@pytest.fixture
def no_apps():
    return AppRegistry({}, data_dirs=[], which=lambda n: None)


def gather(intent, text, cwd, cfg=None, apps=None, **kw):
    cfg = cfg or AppConfig()
    apps = apps or AppRegistry({}, data_dirs=[], which=lambda n: None)
    return cands.gather(intent, text, cwd, {"HOME": str(cwd_home(cwd))}, cfg, apps, now=NOW, **kw)


def cwd_home(cwd: Path) -> Path:
    return Path(os.environ["HOME"])


def names(found):
    return [Path(c.path).name for c in found]


# --- what gets gathered ------------------------------------------------------------------------


def test_files_in_cwd_depth1(project):
    found = gather("open_file", "open the README", project)
    assert names(found) == ["main.py", "README.md", "report.pdf"]
    assert all(c.kind == "file" and c.source == "cwd" for c in found)
    assert [c.id for c in found] == ["c01", "c02", "c03"]
    assert all(Path(c.path).is_absolute() for c in found)


def test_depth2(project):
    cfg = AppConfig.model_validate({"candidates": {"cwd_depth": 2}})
    found = gather("open_file", "open the guide", project, cfg)
    assert "guide.md" in names(found)
    guide = next(c for c in found if c.path.endswith("guide.md"))
    assert "in current folder/docs" in guide.label


def test_hidden_skipped_unless_asked(project):
    assert ".env.local" not in names(gather("open_file", "open the config", project))
    assert ".env.local" in names(gather("open_file", "open the hidden env file", project))
    assert ".env.local" in names(gather("open_file", "open .env.local", project))


def test_directories(project):
    found = gather("open_directory", "open docs", project)
    assert "docs" in names(found) and ".git" not in names(found)
    assert all(c.kind == "directory" for c in found)


def test_type_filter_and_fallback(project):
    assert names(gather("open_file", "open the pdf", project)) == ["report.pdf"]
    # No videos here: don't hide everything.
    assert len(gather("open_file", "open the video", project)) == 3


def test_recent_dirs_newest_first_with_limit(home, project):
    downloads = mkdir(home / "Downloads")
    for i in range(5):
        touch(downloads / f"file{i}.pdf", age_s=(i + 1) * DAY)
    cfg = AppConfig.model_validate({"candidates": {"recent_limit": 3}})
    found = [c for c in gather("open_file", "open the pdf I downloaded", project, cfg)]
    recent = [c for c in found if c.source == "recent"]
    assert names(recent) == ["file0.pdf", "file1.pdf", "file2.pdf"]
    assert "modified yesterday, in Downloads" in recent[0].label


def test_missing_recent_dir_ignored(project):
    cfg = AppConfig.model_validate({"candidates": {"recent_dirs": ["~/Nope"]}})
    assert len(gather("open_file", "open x", project, cfg)) == 3


def test_directories_include_home_folders_and_bookmarks(home, project):
    mkdir(home / "Music")
    mkdir(home / "Downloads")
    cfg = AppConfig.model_validate(
        {"candidates": {"bookmarks": {"Projects": "~/code", "gone": "~/nope"}}}
    )
    found = gather("open_directory", "open my projects folder", project, cfg)
    by_name = {Path(c.path).name: c for c in found}
    assert {"Music", "Downloads", "code", "docs"} <= set(by_name)
    assert by_name["code"].label.endswith('bookmark "projects"')
    assert "nope" not in by_name


def test_dedupe_same_folder(home):
    mkdir(home / "Downloads")
    found = gather("open_directory", "open downloads", home)
    assert names(found).count("Downloads") == 1


def test_applications(no_apps):
    apps = AppRegistry(
        {"vs code": "code", "files": "thunar"},
        data_dirs=[],
        which=lambda n: f"/usr/bin/{n}" if n == "code" else None,
    )
    found = cands.gather("open_application", "open vs code", Path("/"), {}, AppConfig(), apps)
    assert [(c.kind, c.app_name) for c in found] == [("application", "vs code")]
    assert found[0].label == "vs code — application (code)"
    assert found[0].path is None


def test_other_intents_gather_nothing(project):
    assert gather("web_search", "x", project) == []


# --- bounds ------------------------------------------------------------------------------------


def test_symlink_out_of_home_excluded(home, project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    touch(outside / "secret.pdf")
    (project / "escape.pdf").symlink_to(outside / "secret.pdf")
    (project / "escape_dir").symlink_to(outside)
    (project / "inside.md").symlink_to(project / "README.md")
    found = names(gather("open_file", "open x", project))
    assert "escape.pdf" not in found and "inside.md" in found
    assert "escape_dir" not in names(gather("open_directory", "open x", project))


def test_symlinked_dir_not_descended(home, project):
    other = mkdir(home / "other")
    touch(other / "deep.md")
    (project / "linked").symlink_to(other)
    cfg = AppConfig.model_validate({"candidates": {"cwd_depth": 2}})
    assert "deep.md" not in names(gather("open_file", "open x", project, cfg))


def test_max_candidates_cap(home):
    big = mkdir(home / "big")
    for i in range(40):
        touch(big / f"f{i:02d}.txt")
    cfg = AppConfig.model_validate({"candidates": {"max_candidates": 10}})
    found = gather("open_file", "open x", big, cfg)
    assert len(found) <= 10 and found[-1].id == f"c{len(found):02d}"


def test_scan_time_budget(home):
    big = mkdir(home / "big")
    for i in range(20):
        touch(big / f"f{i:02d}.txt")
    ticks = iter(range(1000))
    found = gather("open_file", "open x", big, clock=lambda: next(ticks) * 0.1)
    assert len(found) < 20  # 0.3 s budget at 0.1 s per check: stops early, keeps what it had


def test_outside_home_cwd_allowed(tmp_path, isolated_home):
    elsewhere = mkdir(tmp_path / "srv")
    touch(elsewhere / "notes.md")
    (elsewhere / "link.md").symlink_to(elsewhere / "notes.md")
    assert names(gather("open_file", "open notes", elsewhere)) == ["link.md", "notes.md"]


# --- labels and privacy ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "age, label",
    [
        (5, "just now"),
        (300, "5 minutes ago"),
        (60, "1 minute ago"),
        (7200, "2 hours ago"),
        (8 * 3600, "today"),
        (DAY, "yesterday"),
        (3 * DAY, "3 days ago"),
        (9 * DAY, "last week"),
        (60 * DAY, "in July"),
        (400 * DAY, "in 2025"),
    ],
)
def test_relative_time(age, label):
    assert cands.relative_time(NOW - age, NOW) == label


def test_yesterday_is_by_calendar_day():
    late_yesterday = (datetime.fromtimestamp(NOW) - timedelta(days=1)).replace(hour=23)
    assert cands.relative_time(late_yesterday.timestamp(), NOW) == "yesterday"


@pytest.mark.parametrize(
    "size, text", [(0, "0 bytes"), (900, "900 bytes"), (1536, "1.5 KB"), (5 * 2**20, "5.0 MB")]
)
def test_human_size(size, text):
    assert cands.human_size(size) == text


def test_label_contents(project):
    pdf = next(c for c in gather("open_file", "x", project) if c.path.endswith(".pdf"))
    assert pdf.label == "report.pdf — PDF, 10 bytes, modified 2 days ago, in current folder"
    assert pdf.display == "report.pdf — ~/code/proj · 2 days ago"


def test_no_paths_sent_by_default(home, project):
    found = gather("open_file", "x", project) + gather("open_directory", "x", project)
    assert str(home) not in json.dumps([c.label for c in found])


def test_share_paths(project):
    cfg = AppConfig.model_validate({"privacy": {"share_paths": True}})
    readme = next(c for c in gather("open_file", "x", project, cfg) if "README" in c.path)
    assert f"in {project}" in readme.label


def test_share_filenames_off(project):
    cfg = AppConfig.model_validate({"privacy": {"share_filenames": False}})
    found = gather("open_file", "x", project, cfg)
    labels = json.dumps([c.label for c in found])
    assert "README" not in labels and "report" not in labels
    assert "Markdown file" in labels
    assert "README.md" in json.dumps([c.display for c in found])  # still shown locally


def test_request_hints():
    assert cands.requested_extensions("open the PDF I downloaded") == {".pdf"}
    assert ".png" in cands.requested_extensions("show my latest screenshot")
    assert cands.requested_extensions("open the README") == set()
    assert cands.wants_hidden("open .bashrc") and not cands.wants_hidden("open file.txt")


# --- recent turns (Stage 9) --------------------------------------------------------------------


def recent(*paths, how="listed", turns_ago=1):
    return [cands.RecentPath(path=str(p), how=how, turns_ago=turns_ago) for p in paths]


def test_recent_paths_first_and_labelled(project, home):
    other = touch(home / "Documents" / "plan.md")
    found = gather(
        "open_file",
        "open the main one",
        project,
        recent=[
            *recent(project / "main.py"),
            *recent(other, how="opened", turns_ago=3),
            *recent(project / "gone.py", project / "docs"),  # missing; a folder (wrong kind)
        ],
    )
    assert names(found)[:2] == ["main.py", "plan.md"]
    assert found[0].source == "history" and "listed by the previous request" in found[0].label
    assert "in current folder" in found[0].label
    assert "opened by a request 3 turns ago" in found[1].label and "in Documents" in found[1].label
    assert str(home) not in json.dumps([c.label for c in found])
    assert names(found).count("main.py") == 1  # not offered again from the folder scan
    assert "gone.py" not in names(found)


def test_recent_paths_follow_type_words_and_kind(project):
    listed = recent(project / "main.py", project / "report.pdf", project / "docs")
    assert names(gather("open_file", "open that pdf", project, recent=listed))[0] == "report.pdf"
    dirs = gather("open_directory", "open that folder", project, recent=listed)
    assert dirs[0].source == "history" and names(dirs)[0] == "docs"


def test_recent_hidden_needs_asking(project):
    listed = recent(project / ".env.local")
    assert ".env.local" not in names(gather("open_file", "open it", project, recent=listed))
