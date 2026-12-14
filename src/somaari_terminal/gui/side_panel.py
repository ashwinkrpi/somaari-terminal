"""Side panel: recent commands (History) and saved ones (Favourites), in two tabs.

The panel never runs anything and never writes files. A click asks the window to put the
command in the input (insert_requested); a double-click or Enter asks it to submit the command
like typed input (run_requested), so it goes through the router, security.validate() and the
confirmation dialog like anything else. Favourite edits change favourites.Favourites in memory
and emit `changed`; the window saves them off the GUI thread.

Everything works from the keyboard (the window adds Ctrl+2/Ctrl+3/F6 to get here): in a list,
Enter runs, Shift+Enter inserts, Menu/Shift+F10 opens the row menu, Ctrl+F goes to the filter;
History: Insert or * toggles ★; Favourites: Insert adds, F2 edits, Delete deletes, Ctrl+Up/Down
reorder. Down in a filter goes to its list; Esc clears a filter, otherwise leaves the panel.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from somaari_terminal.favourites import Favourite, FavouriteError, Favourites, make_favourite
from somaari_terminal.gui.terminal_view import key_mods

COMMAND = Qt.ItemDataRole.UserRole  # the row's command text
NONE = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier
ENTER = (Qt.Key.Key_Return, Qt.Key.Key_Enter)
KeyMap = Mapping[tuple[Qt.KeyboardModifier, Qt.Key], Callable[[], None]]
STAR, NO_STAR = "★", "☆"


def recent_unique(entries: list[str], limit: int) -> list[str]:
    """Newest first, each command once, at most `limit` (entries are oldest first)."""
    out: list[str] = []
    seen: set[str] = set()
    for entry in reversed(entries):
        command = entry.strip()
        if command and command not in seen:
            seen.add(command)
            out.append(command)
            if len(out) >= limit:
                break
    return out


class CommandList(QListWidget):
    """A command list for the keyboard: Enter → `activated` (run), Shift+Enter → `inserted`,
    Menu/Shift+F10 → `menu_requested` for the current row, plus the panel's `keys` map
    ((modifiers, key) → action) checked first. Keys it doesn't use (Esc…) go up to the panel."""

    activated = Signal(QListWidgetItem)
    inserted = Signal(QListWidgetItem)
    menu_requested = Signal(QListWidgetItem)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.keys: KeyMap = {}

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        mods, key, item = key_mods(event), event.key(), self.currentItem()
        if (action := self.keys.get((mods, key))) is not None:
            action()
        elif key in ENTER and mods == NONE and item is not None:
            self.activated.emit(item)
        elif key in ENTER and mods == SHIFT and item is not None:
            self.inserted.emit(item)
        elif (key == Qt.Key.Key_Menu or (mods == SHIFT and key == Qt.Key.Key_F10)) and item:
            self.menu_requested.emit(item)  # accepted: no second, mouse-style menu event
        elif key == Qt.Key.Key_Escape:
            event.ignore()  # the panel: back to the command box
        else:
            super().keyPressEvent(event)


class FavouriteDialog(QDialog):
    """Add/edit one favourite: optional name + command. `check` returns an error or None."""

    def __init__(
        self,
        title: str,
        check: Callable[[str, str], str | None],
        command: str = "",
        name: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self._check = check
        self.name_edit = QLineEdit(name)
        self.name_edit.setPlaceholderText("e.g. Docker containers")
        self.command_edit = QLineEdit(command)
        self.command_edit.setMinimumWidth(320)
        self.error_label = QLabel()
        self.error_label.setObjectName("error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        self.save_button = box.button(QDialogButtonBox.StandardButton.Save)
        form = QFormLayout()
        form.addRow("Name (optional)", self.name_edit)
        form.addRow("Command", self.command_edit)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error_label)
        layout.addWidget(box)
        self.command_edit.textChanged.connect(self._update_save)
        self._update_save()
        (self.name_edit if command else self.command_edit).setFocus()

    def _update_save(self) -> None:
        self.save_button.setEnabled(bool(self.command_edit.text().strip()))

    def values(self) -> tuple[str, str]:
        return self.command_edit.text(), self.name_edit.text()

    def accept(self) -> None:
        error = self._check(*self.values())
        if error:
            self.error_label.setText(error)
            self.error_label.show()
            return
        super().accept()


class SidePanel(QDockWidget):
    insert_requested = Signal(str)  # click: put this command in the input
    run_requested = Signal(str)  # double-click / Enter / "Run": submit it like typed input
    copy_requested = Signal(str)
    changed = Signal()  # favourites edited: the window saves them
    leave_requested = Signal()  # Esc: back to the command box

    def __init__(self, favourites: Favourites, limit: int, parent: QWidget | None = None):
        super().__init__("Commands", parent)
        self.setObjectName("side_panel")
        self.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self.setTitleBarWidget(QWidget())  # no title bar: the tabs say what it is
        self.favourites = favourites
        self.limit = limit
        self._history: list[str] = []  # oldest first, as CommandInput keeps it
        self.dialog: FavouriteDialog | None = None

        # History tab
        self.history_filter = QLineEdit()
        self.history_filter.setPlaceholderText("filter…")
        self.history_filter.setClearButtonEnabled(True)
        self.history_list = CommandList()
        self.history_note = QLabel()
        self.history_note.setObjectName("note")
        self.star_button = QPushButton(f"{STAR} Favourite")
        self.star_button.setToolTip("Add the selected command to Favourites, or remove it (Insert)")
        history_page = QWidget()
        col = QVBoxLayout(history_page)
        col.setContentsMargins(4, 4, 4, 4)
        col.addWidget(self.history_filter)
        col.addWidget(self.history_list, 1)
        row = QHBoxLayout()
        row.addWidget(self.history_note, 1)
        row.addWidget(self.star_button)
        col.addLayout(row)

        # Favourites tab
        self.fav_filter = QLineEdit()
        self.fav_filter.setPlaceholderText("filter…")
        self.fav_filter.setClearButtonEnabled(True)
        self.fav_list = CommandList()
        self.add_button = QPushButton("+ Add")
        self.edit_button = QPushButton("Edit")
        self.delete_button = QPushButton("Delete")
        self.up_button = QPushButton("↑")
        self.down_button = QPushButton("↓")
        self.add_button.setToolTip("Add a favourite (Insert)")
        self.edit_button.setToolTip("Edit the selected favourite (F2)")
        self.delete_button.setToolTip("Delete the selected favourite (Delete)")
        self.up_button.setToolTip("Move up (Ctrl+Up)")
        self.down_button.setToolTip("Move down (Ctrl+Down)")
        fav_page = QWidget()
        col = QVBoxLayout(fav_page)
        col.setContentsMargins(4, 4, 4, 4)
        col.addWidget(self.fav_filter)
        col.addWidget(self.fav_list, 1)
        row = QHBoxLayout()
        for button in (
            self.add_button,
            self.edit_button,
            self.delete_button,
            self.up_button,
            self.down_button,
        ):
            row.addWidget(button)
        col.addLayout(row)

        self.tabs = QTabWidget()
        self.tabs.addTab(history_page, "History")
        self.tabs.addTab(fav_page, "Favourites")
        self.message = QLabel()  # last refusal ("looks like it contains a secret", …)
        self.message.setObjectName("error")
        self.message.setWordWrap(True)
        self.message.hide()
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self.tabs, 1)
        col.addWidget(self.message)
        self.setWidget(body)
        self.setMinimumWidth(220)

        for lst in (self.history_list, self.fav_list):
            lst.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            lst.itemClicked.connect(self._insert_item)
            lst.itemDoubleClicked.connect(self._run_item)
            lst.activated.connect(self._run_item)
            lst.inserted.connect(self._insert_item)
            lst.menu_requested.connect(self._key_menu)
        self.history_list.customContextMenuRequested.connect(self._history_menu)
        self.fav_list.customContextMenuRequested.connect(self._fav_menu)
        fav_row = self.fav_list.currentRow
        self.history_list.keys = {
            (NONE, Qt.Key.Key_Insert): self._toggle_selected,
            (NONE, Qt.Key.Key_Asterisk): self._toggle_selected,
            (SHIFT, Qt.Key.Key_Asterisk): self._toggle_selected,  # * is Shift+8 on many layouts
            (CTRL, Qt.Key.Key_F): self.history_filter.setFocus,
        }
        self.fav_list.keys = {
            (NONE, Qt.Key.Key_Insert): lambda: self.open_editor(),
            (NONE, Qt.Key.Key_F2): lambda: self.open_editor(fav_row()),
            (NONE, Qt.Key.Key_Delete): lambda: self.delete(fav_row()),
            (CTRL, Qt.Key.Key_Up): lambda: self.move(fav_row(), -1),
            (CTRL, Qt.Key.Key_Down): lambda: self.move(fav_row(), 1),
            (CTRL, Qt.Key.Key_F): self.fav_filter.setFocus,
        }
        self.history_filter.textChanged.connect(lambda: self._filter(self.history_list))
        self.fav_filter.textChanged.connect(lambda: self._filter(self.fav_list))
        self.star_button.clicked.connect(self._toggle_selected)
        self.add_button.clicked.connect(lambda: self.open_editor())
        self.edit_button.clicked.connect(lambda: self.open_editor(self.fav_list.currentRow()))
        self.delete_button.clicked.connect(lambda: self.delete(self.fav_list.currentRow()))
        self.up_button.clicked.connect(lambda: self.move(self.fav_list.currentRow(), -1))
        self.down_button.clicked.connect(lambda: self.move(self.fav_list.currentRow(), 1))
        self.fav_list.currentRowChanged.connect(self._update_buttons)
        self.history_list.currentRowChanged.connect(self._update_buttons)
        self.refresh_favourites()

    # --- keyboard --------------------------------------------------------------------------

    def current_list(self) -> CommandList:
        return self.fav_list if self.tabs.currentIndex() == 1 else self.history_list

    def focus_tab(self, index: int) -> None:
        """Show tab `index` (0 History, 1 Favourites) and focus its list on a row."""
        self.tabs.setCurrentIndex(index)
        lst = self.current_list()
        if lst.currentRow() < 0 and lst.count():
            lst.setCurrentRow(0)
        lst.setFocus()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        """Keys the focused child didn't use: Down from a filter, Esc."""
        focus, key = self.focusWidget(), event.key()
        filters = {self.history_filter: self.history_list, self.fav_filter: self.fav_list}
        if key == Qt.Key.Key_Down and focus in filters:
            lst = filters[focus]
            visible = [i for i in range(lst.count()) if not lst.item(i).isHidden()]
            if visible and (lst.currentItem() is None or lst.currentItem().isHidden()):
                lst.setCurrentRow(visible[0])
            lst.setFocus()
        elif key == Qt.Key.Key_Escape:
            if focus in filters and focus.text():
                focus.clear()
            else:
                self.leave_requested.emit()
        else:
            super().keyPressEvent(event)

    # --- data ------------------------------------------------------------------------------

    def set_limit(self, limit: int) -> None:
        self.limit = limit
        self.refresh_history()

    def set_history(self, entries: list[str]) -> None:
        """Recall entries, oldest first (CommandInput.history)."""
        self._history = list(entries)
        self.refresh_history()

    def history_commands(self) -> list[str]:
        """What the History tab lists, newest first."""
        return recent_unique(self._history, self.limit)

    def refresh_history(self) -> None:
        lst = self.history_list
        current = lst.currentItem()
        keep = current.data(COMMAND) if current else None
        needle = self.history_filter.text().strip().lower()
        lst.setUpdatesEnabled(False)
        try:
            lst.clear()
            for command in self.history_commands():
                mark = STAR if self.favourites.contains(command) else NO_STAR
                text = f"{mark} {command}"
                item = QListWidgetItem(text)
                item.setData(COMMAND, command)
                item.setToolTip(command)
                lst.addItem(item)
                if needle and needle not in text.lower():
                    item.setHidden(True)
                if command == keep:
                    lst.setCurrentItem(item)
        finally:
            lst.setUpdatesEnabled(True)
        shown = lst.count()
        self.history_note.setText(f"{shown} most recent" if shown else "no commands yet")
        self._update_buttons()

    def refresh_favourites(self, select: int | None = None) -> None:
        lst = self.fav_list
        row = lst.currentRow() if select is None else select
        needle = self.fav_filter.text().strip().lower()
        lst.setUpdatesEnabled(False)
        try:
            lst.clear()
            for fav in self.favourites.items:
                text = (
                    f"{STAR} {fav.name}\n    {fav.command}" if fav.name else f"{STAR} {fav.command}"
                )
                item = QListWidgetItem(text)
                item.setData(COMMAND, fav.command)
                item.setToolTip(fav.command)
                lst.addItem(item)
                if needle and needle not in text.lower():
                    item.setHidden(True)
            if lst.count():
                lst.setCurrentRow(min(max(row, 0), lst.count() - 1))
        finally:
            lst.setUpdatesEnabled(True)
        self.refresh_history()  # the ★ marks follow the favourites

    def _filter(self, lst: QListWidget) -> None:
        box = self.history_filter if lst is self.history_list else self.fav_filter
        needle = box.text().strip().lower()
        for i in range(lst.count()):
            item = lst.item(i)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _update_buttons(self) -> None:
        row = self.fav_list.currentRow()
        has = 0 <= row < self.fav_list.count()
        self.edit_button.setEnabled(has)
        self.delete_button.setEnabled(has)
        self.up_button.setEnabled(has and row > 0)
        self.down_button.setEnabled(has and row < self.fav_list.count() - 1)
        item = self.history_list.currentItem()
        self.star_button.setEnabled(item is not None)
        if item is not None and self.favourites.contains(item.data(COMMAND)):
            self.star_button.setText(f"{NO_STAR} Unfavourite")
        else:
            self.star_button.setText(f"{STAR} Favourite")

    # --- rows → window ---------------------------------------------------------------------

    def _insert_item(self, item: QListWidgetItem) -> None:
        self.insert_requested.emit(item.data(COMMAND))

    def _run_item(self, item: QListWidgetItem) -> None:
        self.run_requested.emit(item.data(COMMAND))

    def _history_menu(self, pos: QPoint) -> None:
        item = self.history_list.itemAt(pos)
        if item is not None:
            self.popup_menu(
                self._menu(item.data(COMMAND), None), self.history_list.viewport().mapToGlobal(pos)
            )

    def _key_menu(self, item: QListWidgetItem) -> None:
        """Menu key / Shift+F10: the row menu at the current row."""
        lst = item.listWidget()
        fav_row = lst.row(item) if lst is self.fav_list else None
        pos = lst.viewport().mapToGlobal(lst.visualItemRect(item).center())
        self.popup_menu(self._menu(item.data(COMMAND), fav_row), pos)

    def _fav_menu(self, pos: QPoint) -> None:
        item = self.fav_list.itemAt(pos)
        if item is not None:
            menu = self._menu(item.data(COMMAND), self.fav_list.row(item))
            self.popup_menu(menu, self.fav_list.viewport().mapToGlobal(pos))

    def popup_menu(self, menu: QMenu, pos: QPoint) -> None:
        menu.exec(pos)

    def _menu(self, command: str, fav_row: int | None) -> QMenu:
        """The right-click menu for one row (fav_row: its index in Favourites, if it is one)."""
        menu = QMenu(self)
        menu.addAction("Run", lambda: self.run_requested.emit(command))
        menu.addAction("Insert into input", lambda: self.insert_requested.emit(command))
        menu.addAction("Copy", lambda: self.copy_requested.emit(command))
        menu.addSeparator()
        if fav_row is not None:
            menu.addAction("Edit…", lambda: self.open_editor(fav_row))
            menu.addAction(f"Remove from {STAR}", lambda: self.delete(fav_row))
        elif self.favourites.contains(command):
            menu.addAction(f"Remove from {STAR}", lambda: self.toggle_favourite(command))
        else:
            menu.addAction(f"Add to {STAR}", lambda: self.toggle_favourite(command))
            menu.addAction(f"Add to {STAR} with a name…", lambda: self.open_editor(None, command))
        return menu

    # --- favourite changes -----------------------------------------------------------------

    def _refuse(self, error: FavouriteError | str) -> None:
        self.message.setText(str(error))
        self.message.show()

    def _changed(self, select: int | None = None) -> None:
        self.message.hide()
        self.refresh_favourites(select)
        self.changed.emit()

    def _toggle_selected(self) -> None:
        item = self.history_list.currentItem()
        if item is not None:
            self.toggle_favourite(item.data(COMMAND))

    def toggle_favourite(self, command: str) -> None:
        """History ★: add the command (no name) or remove it."""
        index = self.favourites.index_of(command)
        try:
            if index is None:
                self.favourites.add(command)
            else:
                self.favourites.remove(index)
        except FavouriteError as e:
            self._refuse(e)
            return
        self._changed()

    def open_editor(self, row: int | None = None, command: str = "") -> None:
        """Add (row None) or edit favourite `row`; Save applies it, errors stay in the dialog."""
        fav: Favourite | None = None
        if row is not None:
            if not 0 <= row < len(self.favourites.items):
                return
            fav = self.favourites.items[row]

        def check(cmd: str, name: str) -> str | None:
            try:
                make_favourite(cmd, name)
                other = self.favourites.index_of(cmd)
                if other is not None and other != row:
                    raise FavouriteError("that command is already a favourite")
            except FavouriteError as e:
                return str(e)
            return None

        dialog = FavouriteDialog(
            "Edit favourite" if fav else "Add favourite",
            check,
            fav.command if fav else command,
            fav.name if fav else "",
            self,
        )
        dialog.accepted.connect(lambda: self._editor_saved(dialog, row))
        dialog.finished.connect(lambda: setattr(self, "dialog", None))
        self.dialog = dialog
        dialog.open()

    def _editor_saved(self, dialog: FavouriteDialog, row: int | None) -> None:
        command, name = dialog.values()
        try:
            if row is None:
                self.favourites.add(command, name)
                row = len(self.favourites.items) - 1
            else:
                self.favourites.update(row, command, name)
        except FavouriteError as e:  # checked in the dialog already; the list may have moved
            self._refuse(e)
            return
        self.tabs.setCurrentIndex(1)
        self._changed(row)

    def confirm_delete(self, fav: Favourite) -> bool:
        answer = QMessageBox.question(
            self,
            "Delete favourite",
            f"Delete “{fav.label}”?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def delete(self, row: int) -> None:
        if not 0 <= row < len(self.favourites.items):
            return
        if not self.confirm_delete(self.favourites.items[row]):
            return
        self.favourites.remove(row)
        self._changed(row)

    def move(self, row: int, step: int) -> None:
        target = self.favourites.move(row, step)
        if target != row:
            self._changed(target)
