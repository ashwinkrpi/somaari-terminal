"""Settings dialog backed by config: edits a subset of keys, saved to the user's config.yaml.

values() returns dotted keys → values; Save hands them to config.save_user_settings(), which
validates the merged config first (nothing is written if it is invalid) and keeps only values
that differ from the defaults. On success `saved(AppConfig)` is emitted and the dialog closes.
Keys never appear here: they live only in .env.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from somaari_terminal.ai.jev_questions import thresholds
from somaari_terminal.config import AppConfig, ConfigError, save_user_settings

PROVIDERS = ("openrouter", "anthropic", "ollama")
PROVIDER_LABELS = {
    "openrouter": "OpenRouter (free router)",
    "anthropic": "Claude API",
    "ollama": "Ollama (local)",
}


def _form(parent: QTabWidget, title: str) -> QFormLayout:
    page = QWidget()
    form = QFormLayout(page)
    parent.addTab(page, title)
    return form


class SettingsDialog(QDialog):
    saved = Signal(object)  # the new AppConfig

    def __init__(self, config: AppConfig, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("somaari-terminal settings")
        self._config = config
        tabs = QTabWidget()

        # Display
        form = _form(tabs, "Display")
        self.show_decisions = QCheckBox("Show the full [AI] decision block")
        self.timestamps = QCheckBox("Timestamp each command")
        form.addRow(self.show_decisions)
        form.addRow(self.timestamps)
        self.panel_commands = QSpinBox()
        self.panel_commands.setRange(1, 1000)
        form.addRow("Commands in the History panel", self.panel_commands)

        # AI
        form = _form(tabs, "AI")
        self.jev_enabled = QCheckBox("Use Jev to route plain-English requests")
        form.addRow(self.jev_enabled)
        self.custom_thresholds = QCheckBox("Custom confidence thresholds")
        self.act_threshold = self._threshold_box()
        self.ask_threshold = self._threshold_box()
        self.custom_thresholds.toggled.connect(self.act_threshold.setEnabled)
        self.custom_thresholds.toggled.connect(self.ask_threshold.setEnabled)
        form.addRow(self.custom_thresholds)
        form.addRow("Act at or above", self.act_threshold)
        form.addRow("Ask (chooser) at or above", self.ask_threshold)
        self.providers = QListWidget()
        self.providers.setMaximumHeight(90)
        up, down = QPushButton("Up"), QPushButton("Down")
        up.clicked.connect(lambda: self._move_provider(-1))
        down.clicked.connect(lambda: self._move_provider(1))
        order = QHBoxLayout()
        order.addWidget(self.providers, 1)
        buttons = QVBoxLayout()
        buttons.addWidget(up)
        buttons.addWidget(down)
        buttons.addStretch()
        order.addLayout(buttons)
        form.addRow(QLabel("Generator providers (tried in order; ticked = used):"))
        form.addRow(order)
        self.models = {name: QLineEdit() for name in PROVIDERS}
        for name in PROVIDERS:
            form.addRow(f"{PROVIDER_LABELS[name]} model", self.models[name])
        self.ollama_enabled = QCheckBox("Ollama on (detected only; never started)")
        self.ollama_host = QLineEdit()
        form.addRow(self.ollama_enabled)
        form.addRow("Ollama URL", self.ollama_host)

        # Privacy
        form = _form(tabs, "Privacy")
        self.allow_cloud = QCheckBox("Allow cloud AI (Jev, OpenRouter, Claude)")
        self.share_paths = QCheckBox("Send full paths (not just folder names)")
        self.share_filenames = QCheckBox("Send file names of `open …` candidates")
        self.output_chars = QSpinBox()
        self.output_chars.setRange(0, 20000)
        self.output_chars.setSingleStep(500)
        self.output_chars.setSpecialValueText("never")
        for box in (self.allow_cloud, self.share_paths, self.share_filenames):
            form.addRow(box)
        form.addRow("Output sent for “summarise that” (chars)", self.output_chars)

        # Apps
        form = _form(tabs, "Apps")
        self.search_engine = QComboBox()
        self.search_engine.addItems(sorted(config.search.engines))
        self.browser = QLineEdit()
        self.browser.setPlaceholderText("system default (xdg-open)")
        self.terminal = QLineEdit()
        form.addRow("Search engine", self.search_engine)
        form.addRow("Browser command", self.browser)
        form.addRow("Terminal for full-screen programs", self.terminal)

        self.error_label = QLabel()
        self.error_label.setObjectName("error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(self.save)
        box.rejected.connect(self.reject)
        self.save_button = box.button(QDialogButtonBox.StandardButton.Save)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(self.error_label)
        layout.addWidget(box)
        self.load(config)

    @staticmethod
    def _threshold_box() -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(0.0, 1.0)
        box.setSingleStep(0.05)
        box.setDecimals(2)
        return box

    def _move_provider(self, step: int) -> None:
        row = self.providers.currentRow()
        target = row + step
        if row < 0 or not 0 <= target < self.providers.count():
            return
        item = self.providers.takeItem(row)
        self.providers.insertItem(target, item)
        self.providers.setCurrentRow(target)

    def load(self, cfg: AppConfig) -> None:
        """Fill every widget from `cfg`."""
        self._config = cfg
        self.show_decisions.setChecked(cfg.ui.show_decisions)
        self.timestamps.setChecked(cfg.ui.timestamps)
        self.panel_commands.setValue(cfg.history.panel_commands)
        self.jev_enabled.setChecked(cfg.jev.enabled)
        custom = cfg.router.act_threshold is not None or cfg.router.ask_threshold is not None
        act, ask = thresholds(cfg)
        self.custom_thresholds.setChecked(custom)
        self.act_threshold.setValue(act)
        self.ask_threshold.setValue(ask)
        self.act_threshold.setEnabled(custom)
        self.ask_threshold.setEnabled(custom)
        self.providers.clear()
        listed = list(cfg.generator.providers)
        for name in listed + [p for p in PROVIDERS if p not in listed]:
            item = QListWidgetItem(PROVIDER_LABELS[name])
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = name in listed
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.providers.addItem(item)
        self.models["openrouter"].setText(cfg.generator.models.get("openrouter", ""))
        self.models["anthropic"].setText(cfg.generator.models.get("anthropic", ""))
        self.models["ollama"].setText(cfg.ollama.model)
        self.ollama_enabled.setChecked(cfg.ollama.enabled)
        self.ollama_host.setText(cfg.ollama.host)
        self.allow_cloud.setChecked(cfg.privacy.allow_cloud)
        self.share_paths.setChecked(cfg.privacy.share_paths)
        self.share_filenames.setChecked(cfg.privacy.share_filenames)
        self.output_chars.setValue(cfg.privacy.output_chars)
        self.search_engine.setCurrentText(cfg.search.engine)
        self.browser.setText(cfg.browser.command or "")
        self.terminal.setText(cfg.terminal.handoff_terminal)
        self.error_label.hide()

    def provider_order(self) -> list[str]:
        """Ticked providers, in list order."""
        out = []
        for row in range(self.providers.count()):
            item = self.providers.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                out.append(item.data(Qt.ItemDataRole.UserRole))
        return out

    def values(self) -> dict[str, Any]:
        """Dotted config keys → the values shown."""
        custom = self.custom_thresholds.isChecked()
        models = dict(self._config.generator.models)
        models["openrouter"] = self.models["openrouter"].text().strip()
        models["anthropic"] = self.models["anthropic"].text().strip()
        return {
            "ui.show_decisions": self.show_decisions.isChecked(),
            "ui.timestamps": self.timestamps.isChecked(),
            "history.panel_commands": self.panel_commands.value(),
            "jev.enabled": self.jev_enabled.isChecked(),
            "router.act_threshold": round(self.act_threshold.value(), 2) if custom else None,
            "router.ask_threshold": round(self.ask_threshold.value(), 2) if custom else None,
            "generator.providers": self.provider_order(),
            "generator.models": models,
            "ollama.enabled": self.ollama_enabled.isChecked(),
            "ollama.model": self.models["ollama"].text().strip(),
            "ollama.host": self.ollama_host.text().strip(),
            "privacy.allow_cloud": self.allow_cloud.isChecked(),
            "privacy.share_paths": self.share_paths.isChecked(),
            "privacy.share_filenames": self.share_filenames.isChecked(),
            "privacy.output_chars": self.output_chars.value(),
            "search.engine": self.search_engine.currentText(),
            "browser.command": self.browser.text().strip() or None,
            "terminal.handoff_terminal": self.terminal.text().strip(),
        }

    def save(self) -> None:
        try:
            cfg = save_user_settings(self.values())
        except ConfigError as e:
            self.error_label.setText(str(e))
            self.error_label.show()
            return
        self._config = cfg
        self.error_label.hide()
        self.saved.emit(cfg)
        self.accept()
