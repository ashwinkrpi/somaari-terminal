from pathlib import Path

import pytest
import yaml

from somaari_terminal.config import (
    DEFAULT_CONFIG_PATH,
    AppConfig,
    ConfigError,
    app_paths,
    get_config,
    load_config,
    migrate_legacy_dirs,
)


def test_paths_follow_xdg_and_stay_in_tmp(isolated_home):
    p = app_paths()
    assert p.config_dir == isolated_home / ".config" / "somaari-terminal"
    assert p.config_file == p.config_dir / "config.yaml"
    assert p.data_dir == isolated_home / ".local" / "share" / "somaari-terminal"
    assert p.log_dir == p.data_dir / "logs"
    assert p.history_dir == p.data_dir / "history"


def test_app_paths_creates_nothing(isolated_home):
    app_paths()
    assert not (isolated_home / ".config").exists()
    assert not (isolated_home / ".local").exists()


def test_default_yaml_loads_with_required_values():
    cfg = load_config()
    assert cfg.ollama.enabled is False
    assert cfg.privacy.allow_cloud is True
    assert cfg.generator.providers == ["openrouter", "anthropic"]  # free tier first
    # Anthropic id confirmed in the Claude API docs in Stage 8 (it was a null placeholder).
    assert cfg.generator.models == {
        "anthropic": "claude-haiku-4-5",
        "openrouter": "openrouter/free",
    }
    assert cfg.generator.timeouts["openrouter"] > cfg.generator.timeouts["anthropic"]
    assert cfg.privacy.output_chars == 2000
    assert cfg.terminal.shell == "/bin/bash"
    assert "htop" in cfg.terminal.handoff_programs
    assert cfg.terminal.handoff_programs_no_args == ["python", "python3", "bash", "zsh"]


def test_default_yaml_matches_model_defaults():
    # Keeps config/default.yaml and the Pydantic defaults from drifting apart.
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text())
    assert AppConfig.model_validate(raw) == AppConfig()
    assert set(raw) == set(AppConfig.model_fields)


def test_user_overlay_merges_nested_sections(user_config_file):
    user_config_file.write_text("ui:\n  font_size: 14\nlogging:\n  level: debug\n")
    cfg = load_config()
    assert cfg.ui.font_size == 14
    assert cfg.ui.theme == "dark"  # sibling key kept from default
    assert cfg.logging.level == "DEBUG"
    assert cfg.logging.enabled is True


def test_user_overlay_lists_replace(user_config_file):
    user_config_file.write_text("browser:\n  fallbacks: [chromium]\n")
    assert load_config().browser.fallbacks == ["chromium"]


def test_empty_user_file_is_ignored(user_config_file):
    user_config_file.write_text("")
    assert load_config() == load_config(user_path=Path("/nonexistent/config.yaml"))


def test_missing_default_falls_back_to_model_defaults(tmp_path):
    cfg = load_config(default_path=tmp_path / "nope.yaml")
    assert cfg == AppConfig()


@pytest.mark.parametrize(
    "yaml_text, fragment",
    [
        ("ui:\n  font_size: 2\n", "ui.font_size"),
        ("bogus_section: {}\n", "bogus_section"),
        ("ui:\n  colour: red\n", "ui.colour"),
        ("generator:\n  providers: [anthropic, anthropic]\n", "providers must not repeat"),
        ("generator:\n  providers: [openai]\n", "generator.providers.0"),
        ("search:\n  engines:\n    x: https://x.test/\n", "{query}"),
        ("search:\n  engines:\n    x: http://x.test/?q={query}\n", "https"),
        ("search:\n  engine: yahoo\n", "not in search.engines"),
        ("search:\n  prefixes: ['?', ' ']\n", "must not be empty"),
        ("logging:\n  level: LOUD\n", "logging.level"),
        ("ollama:\n  enabled: maybe\n", "ollama.enabled"),
        ("generator:\n  models:\n    anthropic: ' '\n", "must not be empty"),
        ("generator:\n  models:\n    ollama: x\n", "generator.models.ollama"),
        ("generator:\n  timeouts:\n    openrouter: 0\n", "must be > 0"),
        ("privacy:\n  output_chars: -1\n", "privacy.output_chars"),
    ],
)
def test_validation_errors_name_the_field(user_config_file, yaml_text, fragment):
    user_config_file.write_text(yaml_text)
    with pytest.raises(ConfigError) as exc:
        load_config()
    assert fragment in str(exc.value)
    assert str(user_config_file) in str(exc.value)


def test_malformed_yaml_raises_config_error(user_config_file):
    user_config_file.write_text("ui: [unclosed\n")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_config()


def test_non_mapping_top_level_rejected(user_config_file):
    user_config_file.write_text("- a\n- b\n")
    with pytest.raises(ConfigError, match="mapping"):
        load_config()


def test_config_is_immutable():
    cfg = load_config()
    with pytest.raises(ValueError):
        cfg.ui.font_size = 20


def test_get_config_is_cached_and_reloadable(user_config_file):
    first = get_config()
    assert get_config() is first
    user_config_file.write_text("ui:\n  font_size: 16\n")
    assert get_config().ui.font_size == 11
    get_config.cache_clear()
    assert get_config().ui.font_size == 16


def test_only_config_module_reads_yaml():
    src = Path(__file__).resolve().parents[1] / "src" / "somaari_terminal"
    offenders = [
        p.name
        for p in src.rglob("*.py")
        if p.name != "config.py" and "import yaml" in p.read_text()
    ]
    assert offenders == []


@pytest.mark.parametrize(
    "yaml_text, fragment",
    [
        ("candidates:\n  cwd_depth: 3\n", "candidates.cwd_depth"),
        ("candidates:\n  max_candidates: 500\n", "candidates.max_candidates"),
        ("candidates:\n  recent_dirs: [Downloads]\n", "must be absolute"),
        ("candidates:\n  bookmarks: {projects: code}\n", "must be absolute"),
    ],
)
def test_candidates_validation(user_config_file, yaml_text, fragment):
    user_config_file.write_text(yaml_text)
    with pytest.raises(ConfigError, match=fragment):
        load_config()


def test_candidates_defaults_and_bookmark_names(user_config_file):
    cfg = load_config()
    assert cfg.candidates.recent_dirs == ["~/Downloads", "~/Documents", "~/Desktop"]
    assert cfg.candidates.bookmarks == {}
    assert cfg.privacy.share_filenames is True and cfg.privacy.share_paths is False
    user_config_file.write_text("candidates:\n  bookmarks: {'My  Projects': ~/code}\n")
    assert load_config().candidates.bookmarks == {"my projects": "~/code"}


def _legacy(home: Path) -> tuple[Path, Path, Path, Path]:
    config, data = home / ".config", home / ".local" / "share"
    return (
        config / "somaari-ai",
        data / "somaari-ai",
        config / "somaari-terminal",
        data / "somaari-terminal",
    )


def test_migrate_moves_both_old_folders(isolated_home):
    old_config, old_data, new_config, new_data = _legacy(isolated_home)
    old_config.mkdir(parents=True)
    (old_config / "config.yaml").write_text("ui:\n  font_size: 14\n")
    (old_data / "history").mkdir(parents=True)

    notes = migrate_legacy_dirs()

    assert not old_config.exists() and not old_data.exists()
    assert (new_config / "config.yaml").read_text() == "ui:\n  font_size: 14\n"
    assert (new_data / "history").is_dir()
    assert len(notes) == 2 and all(n.startswith("moved ") for n in notes)
    assert migrate_legacy_dirs() == []  # nothing left to do on the next start


def test_migrate_handles_each_folder_on_its_own(isolated_home):
    old_config, old_data, new_config, new_data = _legacy(isolated_home)
    old_config.mkdir(parents=True)
    assert len(migrate_legacy_dirs()) == 1
    assert new_config.is_dir() and not new_data.exists() and not old_data.exists()


def test_migrate_keeps_new_folder_when_both_exist(isolated_home):
    old_config, _, new_config, _ = _legacy(isolated_home)
    old_config.mkdir(parents=True)
    (old_config / "config.yaml").write_text("old\n")
    new_config.mkdir(parents=True)
    (new_config / "config.yaml").write_text("new\n")

    notes = migrate_legacy_dirs()

    assert (new_config / "config.yaml").read_text() == "new\n"
    assert (old_config / "config.yaml").read_text() == "old\n"  # not merged, not deleted
    assert len(notes) == 1 and str(old_config) in notes[0] and notes[0].startswith("both ")


def test_migrate_reports_a_failed_move(isolated_home, monkeypatch):
    old_config, _, new_config, _ = _legacy(isolated_home)
    old_config.mkdir(parents=True)

    def refuse(self, target):
        raise OSError("read-only")

    monkeypatch.setattr(Path, "rename", refuse)
    notes = migrate_legacy_dirs()
    assert len(notes) == 1 and notes[0].startswith("could not move") and old_config.is_dir()
    assert not new_config.exists()


def test_migrate_with_no_old_folders_does_nothing(isolated_home):
    assert migrate_legacy_dirs() == []
    assert not (isolated_home / ".config" / "somaari-terminal").exists()
