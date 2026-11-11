"""Settings: config.save_user_settings and the settings dialog (round trip through config.yaml)."""

from __future__ import annotations

import pytest
import yaml
from PySide6.QtCore import Qt

from somaari_terminal.config import (
    AppConfig,
    ConfigError,
    app_paths,
    get_config,
    load_config,
    save_user_settings,
)
from somaari_terminal.gui.settings_dialog import SettingsDialog


def user_yaml() -> dict:
    return yaml.safe_load(app_paths().config_file.read_text()) or {}


# --- save_user_settings ------------------------------------------------------------------------


def test_save_writes_only_overrides_and_round_trips():
    cfg = save_user_settings(
        {"ui.timestamps": True, "ui.show_decisions": True, "search.engine": "brave"}
    )
    assert cfg.ui.timestamps and cfg.search.engine == "brave"
    assert user_yaml() == {"ui": {"timestamps": True}, "search": {"engine": "brave"}}
    reloaded = load_config()
    assert reloaded.ui.timestamps and reloaded.search.engine == "brave"
    assert reloaded.ui.show_decisions  # default, not written
    assert app_paths().config_file.read_text().startswith("# somaari-terminal user settings")


def test_back_to_default_removes_the_key(user_config_file):
    user_config_file.write_text("ui:\n  font_size: 14\n  timestamps: true\n")
    save_user_settings({"ui.timestamps": False})
    assert user_yaml() == {"ui": {"font_size": 14}}  # other user keys kept
    save_user_settings({"ui.font_size": 11})  # the default
    assert user_yaml() == {}


def test_get_config_sees_the_change():
    assert not get_config().ui.timestamps
    save_user_settings({"ui.timestamps": True})
    assert get_config().ui.timestamps


def test_invalid_settings_write_nothing(user_config_file):
    user_config_file.write_text("ui:\n  timestamps: true\n")
    before = user_config_file.read_text()
    with pytest.raises(ConfigError, match="ask_threshold"):
        save_user_settings({"router.act_threshold": 0.4, "router.ask_threshold": 0.9})
    with pytest.raises(ConfigError, match="ollama.host"):
        save_user_settings({"ollama.host": "localhost:11434"})
    with pytest.raises(ConfigError, match="search.engine"):
        save_user_settings({"search.engine": "altavista"})
    assert user_config_file.read_text() == before


def test_nested_dict_setting():
    models = {"openrouter": "openrouter/free", "anthropic": "claude-sonnet-4-5"}
    cfg = save_user_settings({"generator.models": models})
    assert cfg.generator.models["anthropic"] == "claude-sonnet-4-5"
    assert user_yaml() == {"generator": {"models": models}}


# --- the dialog --------------------------------------------------------------------------------


@pytest.fixture
def dialog(qtbot):
    d = SettingsDialog(AppConfig())
    qtbot.addWidget(d)
    return d


def item_names(dialog):
    return [
        dialog.providers.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(dialog.providers.count())
    ]


def test_dialog_shows_the_config(qtbot):
    cfg = AppConfig.model_validate(
        {
            "ui": {"timestamps": True, "show_decisions": False},
            "router": {"act_threshold": 0.8, "ask_threshold": 0.4},
            "generator": {"providers": ["anthropic"]},
            "privacy": {"share_paths": True, "output_chars": 0},
            "search": {"engine": "google"},
        }
    )
    d = SettingsDialog(cfg)
    qtbot.addWidget(d)
    assert d.timestamps.isChecked() and not d.show_decisions.isChecked()
    assert d.custom_thresholds.isChecked() and d.act_threshold.value() == 0.8
    assert item_names(d) == ["anthropic", "openrouter", "ollama"]
    assert d.provider_order() == ["anthropic"]
    assert d.share_paths.isChecked() and d.output_chars.text() == "never"
    assert d.search_engine.currentText() == "google"
    assert d.values()["router.ask_threshold"] == 0.4


def test_unchanged_dialog_saves_an_empty_overlay(qtbot, dialog):
    with qtbot.waitSignal(dialog.saved, timeout=1000) as saved:
        dialog.save()
    assert saved.args[0] == AppConfig.model_validate(load_config().model_dump())
    assert user_yaml() == {}


def test_dialog_round_trip(qtbot, dialog):
    dialog.timestamps.setChecked(True)
    dialog.show_decisions.setChecked(False)
    dialog.jev_enabled.setChecked(False)
    dialog.custom_thresholds.setChecked(True)
    dialog.act_threshold.setValue(0.9)
    dialog.ask_threshold.setValue(0.6)
    # Ollama first and ticked; Claude unticked.
    dialog.providers.setCurrentRow(2)
    dialog._move_provider(-1)
    dialog._move_provider(-1)
    dialog.providers.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.providers.item(2).setCheckState(Qt.CheckState.Unchecked)
    dialog.models["ollama"].setText("llama3.2:1b")
    dialog.models["anthropic"].setText("claude-sonnet-4-5")
    dialog.ollama_enabled.setChecked(True)
    dialog.allow_cloud.setChecked(False)
    dialog.share_filenames.setChecked(False)
    dialog.output_chars.setValue(500)
    dialog.search_engine.setCurrentText("brave")
    dialog.browser.setText("chromium")
    dialog.terminal.setText("lxterminal")
    dialog.panel_commands.setValue(20)
    with qtbot.waitSignal(dialog.saved, timeout=1000) as saved:
        dialog.save()
    cfg = load_config()
    assert saved.args[0] == cfg
    assert cfg.ui.timestamps and not cfg.ui.show_decisions and not cfg.jev.enabled
    assert (cfg.router.act_threshold, cfg.router.ask_threshold) == (0.9, 0.6)
    assert cfg.generator.providers == ["ollama", "openrouter"]
    assert cfg.generator.models["anthropic"] == "claude-sonnet-4-5"
    assert cfg.ollama.enabled and cfg.ollama.model == "llama3.2:1b"
    assert not cfg.privacy.allow_cloud and not cfg.privacy.share_filenames
    assert cfg.privacy.output_chars == 500
    assert cfg.search.engine == "brave" and cfg.browser.command == "chromium"
    assert cfg.terminal.handoff_terminal == "lxterminal"
    assert cfg.history.panel_commands == 20
    assert not dialog.isVisible()

    # Reopened on the saved config, the dialog shows what was saved.
    again = SettingsDialog(cfg)
    qtbot.addWidget(again)
    assert again.values() == dialog.values()


def test_default_thresholds_are_not_written(qtbot, dialog):
    dialog.custom_thresholds.setChecked(False)
    dialog.save()
    assert "router" not in user_yaml()


def test_invalid_values_show_an_error_and_write_nothing(qtbot, dialog):
    dialog.show()
    dialog.custom_thresholds.setChecked(True)
    dialog.act_threshold.setValue(0.3)
    dialog.ask_threshold.setValue(0.8)
    saved = []
    dialog.saved.connect(saved.append)
    dialog.save()
    assert saved == [] and dialog.isVisible()
    assert dialog.error_label.isVisible() and "ask_threshold" in dialog.error_label.text()
    assert not app_paths().config_file.exists()
    dialog.models["openrouter"].setText("  ")
    dialog.custom_thresholds.setChecked(False)
    dialog.save()
    assert "generator.models.openrouter" in dialog.error_label.text()
    assert not app_paths().config_file.exists()


def test_dialog_never_shows_keys(qtbot, dialog, monkeypatch):
    from PySide6.QtWidgets import QLineEdit

    secret = "sk-or-v1-" + "s" * 32
    monkeypatch.setenv("OPENROUTER_API_KEY", secret)
    d = SettingsDialog(AppConfig())
    qtbot.addWidget(d)
    assert all(secret not in e.text() for e in d.findChildren(QLineEdit))
    assert all("key" not in k for k in d.values())


def test_cli_config_lists_exactly_the_dialog_settings(qtbot):
    """`config` in the CLI (config.SETTINGS_KEYS) and the dialog edit the same keys, and a
    value written by `config set` is what the dialog then shows."""
    from somaari_terminal.config import SETTINGS_KEYS, save_user_settings

    dialog = SettingsDialog(AppConfig())
    qtbot.addWidget(dialog)
    assert set(dialog.values()) == set(SETTINGS_KEYS)
    cfg = save_user_settings({"ui.timestamps": True, "search.engine": "google"})
    dialog.load(cfg)
    assert dialog.values()["ui.timestamps"] is True
    assert dialog.values()["search.engine"] == "google"
