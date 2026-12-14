"""favourites.py: the favourites store (no GUI)."""

from __future__ import annotations

import json
import stat

import pytest
from pydantic import ValidationError

from somaari_terminal.favourites import (
    MAX_NAME_CHARS,
    Favourite,
    FavouriteError,
    Favourites,
    make_favourite,
)

SECRET = "export OPENROUTER_API_KEY=sk-or-v1-abcdefabcdefabcdefabcdef"


@pytest.fixture
def store(tmp_path):
    return Favourites(tmp_path / "data" / "favourites.json")


def save(store):
    store.save(*store.snapshot())


def test_round_trip_add_edit_move_remove(store):
    store.add("docker ps -a", "Docker containers")
    store.add("  ls -lah  ")
    store.add("df -h")
    store.update(1, "ls -la", "List")
    assert store.move(2, -1) == 1
    store.remove(0)
    save(store)
    again = Favourites(store.path)
    assert [(f.name, f.command) for f in again.load()] == [("", "df -h"), ("List", "ls -la")]


def test_file_and_dir_are_private(store):
    store.add("uptime")
    save(store)
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700


def test_missing_and_corrupt_files_load_empty(store, caplog):
    assert store.load() == []
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{not json", encoding="utf-8")
    assert store.load() == []
    assert "could not read favourites" in caplog.text
    store.path.write_text(json.dumps([{"command": "ls", "extra": 1}]), encoding="utf-8")
    assert store.load() == []  # extra fields are forbidden


def test_load_drops_duplicates_and_secrets(store):
    store.path.parent.mkdir(parents=True)
    rows = [{"command": "ls"}, {"command": "ls"}, {"command": SECRET}, {"command": "pwd"}]
    store.path.write_text(json.dumps(rows), encoding="utf-8")
    assert [f.command for f in store.load()] == ["ls", "pwd"]


@pytest.mark.parametrize(
    ("command", "name", "why"),
    [
        ("", "", "empty"),
        ("   ", "", "empty"),
        ("echo a\necho b", "", "one line"),
        (SECRET, "", "secret"),
        ("curl -H 'Authorization: Bearer abcdef123456789012345' x", "", "secret"),
        ("ls", "x" * (MAX_NAME_CHARS + 1), "name is longer"),
        ("export TOKEN=[REDACTED]", "", "[REDACTED]"),
    ],
)
def test_refused(command, name, why):
    with pytest.raises(FavouriteError, match=why):
        make_favourite(command, name)


def test_secret_is_never_written(store):
    with pytest.raises(FavouriteError):
        store.add(SECRET)
    save(store)
    assert "sk-or" not in store.path.read_text(encoding="utf-8")


def test_duplicates_refused(store):
    store.add("ls")
    store.add("pwd")
    with pytest.raises(FavouriteError, match="already"):
        store.add(" ls ")
    with pytest.raises(FavouriteError, match="already"):
        store.update(1, "ls")
    store.update(0, "ls", "renamed")  # the same row keeps its command
    assert store.items[0].name == "renamed"


def test_move_at_the_ends_does_nothing(store):
    store.add("a")
    store.add("b")
    assert store.move(0, -1) == 0
    assert store.move(1, 1) == 1
    assert [f.command for f in store.items] == ["a", "b"]


def test_older_snapshot_never_overwrites_newer(store):
    store.add("a")
    old = store.snapshot()
    store.add("b")
    save(store)
    store.save(*old)  # a slow worker finishing late
    assert [f.command for f in Favourites(store.path).load()] == ["a", "b"]


def test_contains_and_label(store):
    store.add("htop", "Processes")
    assert store.contains(" htop") and not store.contains("top")
    assert store.items[0].label == "Processes"
    assert Favourite(command="ls").label == "ls"


def test_model_forbids_extra_fields():
    with pytest.raises(ValidationError):
        Favourite.model_validate({"command": "ls", "run": True})


def test_no_path_means_no_file(tmp_path):
    store = Favourites(None)
    store.add("ls")
    store.save(*store.snapshot())
    assert store.load() == [] and not list(tmp_path.rglob("favourites.json*"))


def test_index_stays_in_sync_across_mutations(store):
    store.add("a")
    store.add("b")
    store.add("c")
    store.move(0, 1)  # b, a, c
    assert store.index_of("b") == 0 and store.index_of("a") == 1 and store.index_of("c") == 2
    store.update(1, "d")  # b, d, c
    assert not store.contains("a") and store.index_of("d") == 1
    store.remove(0)  # d, c
    assert not store.contains("b") and store.index_of("d") == 0 and store.index_of("c") == 1
