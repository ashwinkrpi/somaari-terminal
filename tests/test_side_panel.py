"""gui/side_panel.py: History + Favourites tabs (pytest-qt, offscreen)."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt

from somaari_terminal.favourites import Favourites
from somaari_terminal.gui.side_panel import COMMAND, NO_STAR, STAR, SidePanel, recent_unique

SECRET = "export OPENROUTER_API_KEY=sk-or-v1-abcdefabcdefabcdefabcdef"


@pytest.fixture
def panel(qtbot):
    p = SidePanel(Favourites(None), limit=3)
    qtbot.addWidget(p)
    p.show()
    return p


def texts(lst):
    return [lst.item(i).text() for i in range(lst.count())]


def visible(lst):
    return [lst.item(i).data(COMMAND) for i in range(lst.count()) if not lst.item(i).isHidden()]


def test_recent_unique_newest_first():
    assert recent_unique(["a", "b", "a", " ", "c", "b"], 10) == ["b", "c", "a"]
    assert recent_unique(["a", "b", "c"], 2) == ["c", "b"]


def test_history_shows_newest_n(panel):
    panel.set_history(["ls", "pwd", "ls", "df -h", "uptime"])
    assert panel.history_commands() == ["uptime", "df -h", "ls"]
    assert texts(panel.history_list)[0] == f"{NO_STAR} uptime"
    assert panel.history_note.text() == "3 most recent"
    panel.set_limit(5)
    assert panel.history_list.count() == 4  # ls only once


def test_filter(panel):
    panel.set_limit(10)
    panel.set_history(["git status", "ls", "git log"])
    panel.history_filter.setText("GIT")
    assert visible(panel.history_list) == ["git log", "git status"]
    panel.history_filter.clear()
    assert len(visible(panel.history_list)) == 3


def test_star_adds_to_favourites_and_back(qtbot, panel):
    panel.set_history(["ls", "docker ps -a"])
    panel.history_list.setCurrentRow(0)
    with qtbot.waitSignal(panel.changed):
        qtbot.mouseClick(panel.star_button, Qt.MouseButton.LeftButton)
    assert texts(panel.fav_list) == [f"{STAR} docker ps -a"]
    assert texts(panel.history_list)[0] == f"{STAR} docker ps -a"
    assert "Unfavourite" in panel.star_button.text()
    panel.toggle_favourite("docker ps -a")
    assert panel.fav_list.count() == 0


def test_secret_is_refused_with_a_message(panel):
    panel.set_history([SECRET])
    panel.toggle_favourite(SECRET)
    assert panel.fav_list.count() == 0
    assert panel.message.isVisibleTo(panel) and "secret" in panel.message.text()
    assert "sk-or" not in panel.message.text()


def test_click_inserts_double_click_and_enter_run(qtbot, panel):
    panel.set_history(["echo hi"])
    lst = panel.history_list
    rect = lst.visualItemRect(lst.item(0))
    with qtbot.waitSignal(panel.insert_requested) as ins:
        qtbot.mouseClick(lst.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert ins.args == ["echo hi"]
    with qtbot.waitSignal(panel.run_requested) as run:  # after the click's press, as for real
        qtbot.mouseDClick(lst.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert run.args == ["echo hi"]
    lst.setCurrentRow(0)
    with qtbot.waitSignal(panel.run_requested) as run:
        qtbot.keyClick(lst, Qt.Key.Key_Return)
    assert run.args == ["echo hi"]


def test_menu_actions(panel):
    panel.set_history(["uptime"])
    labels = [a.text() for a in panel._menu("uptime", None).actions() if a.text()]
    assert labels == [
        "Run",
        "Insert into input",
        "Copy",
        f"Add to {STAR}",
        f"Add to {STAR} with a name…",
    ]
    panel.toggle_favourite("uptime")
    labels = [a.text() for a in panel._menu("uptime", 0).actions() if a.text()]
    assert labels[-2:] == ["Edit…", f"Remove from {STAR}"]


def test_add_dialog(qtbot, panel):
    panel.open_editor()
    dialog = panel.dialog
    assert dialog is not None and not dialog.save_button.isEnabled()
    dialog.command_edit.setText(SECRET)
    dialog.accept()
    assert dialog.isVisible() and "secret" in dialog.error_label.text()
    dialog.command_edit.setText("docker ps -a")
    dialog.name_edit.setText("Docker containers")
    with qtbot.waitSignal(panel.changed):
        dialog.accept()
    assert texts(panel.fav_list) == [f"{STAR} Docker containers\n    docker ps -a"]
    assert panel.tabs.currentIndex() == 1


def test_edit_dialog_refuses_a_duplicate(qtbot, panel):
    panel.favourites.add("ls")
    panel.favourites.add("pwd")
    panel.refresh_favourites()
    panel.open_editor(1)
    dialog = panel.dialog
    assert dialog.command_edit.text() == "pwd"
    dialog.command_edit.setText("ls")
    dialog.accept()
    assert "already" in dialog.error_label.text()
    dialog.command_edit.setText("pwd -P")
    with qtbot.waitSignal(panel.changed):
        dialog.accept()
    assert [f.command for f in panel.favourites.items] == ["ls", "pwd -P"]


def test_delete_asks_first(qtbot, panel, monkeypatch):
    panel.favourites.add("ls")
    panel.refresh_favourites()
    monkeypatch.setattr(panel, "confirm_delete", lambda fav: False)
    panel.delete(0)
    assert panel.fav_list.count() == 1
    monkeypatch.setattr(panel, "confirm_delete", lambda fav: True)
    with qtbot.waitSignal(panel.changed):
        qtbot.mouseClick(panel.delete_button, Qt.MouseButton.LeftButton)
    assert panel.fav_list.count() == 0 and not panel.delete_button.isEnabled()


def test_reorder_buttons(qtbot, panel):
    for c in ("a", "b", "c"):
        panel.favourites.add(c)
    panel.refresh_favourites(select=2)
    assert not panel.down_button.isEnabled()
    qtbot.mouseClick(panel.up_button, Qt.MouseButton.LeftButton)
    assert [f.command for f in panel.favourites.items] == ["a", "c", "b"]
    assert panel.fav_list.currentRow() == 1


# --- keyboard ----------------------------------------------------------------------------------


@pytest.fixture
def favs(panel):
    for c in ("a", "b", "c"):
        panel.favourites.add(c)
    panel.refresh_favourites(select=0)
    panel.focus_tab(1)
    return panel


def test_focus_tab_selects_a_row(qtbot, panel):
    panel.set_history(["ls"])
    panel.focus_tab(0)
    assert panel.history_list.currentRow() == 0 and panel.current_list() is panel.history_list


def test_insert_key_toggles_star(qtbot, panel):
    panel.set_history(["ls"])
    panel.focus_tab(0)
    with qtbot.waitSignal(panel.changed):
        qtbot.keyClick(panel.history_list, Qt.Key.Key_Insert)
    assert panel.favourites.contains("ls")
    qtbot.keyClick(panel.history_list, Qt.Key.Key_Asterisk, Qt.KeyboardModifier.ShiftModifier)
    assert not panel.favourites.contains("ls")


def test_enter_runs_shift_enter_inserts(qtbot, favs):
    with qtbot.waitSignal(favs.run_requested) as run:
        qtbot.keyClick(favs.fav_list, Qt.Key.Key_Return)
    assert run.args == ["a"]
    with qtbot.waitSignal(favs.insert_requested) as ins:
        qtbot.keyClick(favs.fav_list, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert ins.args == ["a"]


def test_f2_edits_and_insert_adds(qtbot, favs):
    qtbot.keyClick(favs.fav_list, Qt.Key.Key_F2)
    assert favs.dialog is not None and favs.dialog.command_edit.text() == "a"
    favs.dialog.reject()
    qtbot.keyClick(favs.fav_list, Qt.Key.Key_Insert)
    assert favs.dialog is not None and favs.dialog.command_edit.text() == ""
    favs.dialog.reject()


def test_delete_key_and_ctrl_arrows(qtbot, favs, monkeypatch):
    ctrl = Qt.KeyboardModifier.ControlModifier
    qtbot.keyClick(favs.fav_list, Qt.Key.Key_Down, ctrl)
    assert [f.command for f in favs.favourites.items] == ["b", "a", "c"]
    assert favs.fav_list.currentRow() == 1
    qtbot.keyClick(favs.fav_list, Qt.Key.Key_Up, ctrl)
    assert [f.command for f in favs.favourites.items] == ["a", "b", "c"]
    monkeypatch.setattr(favs, "confirm_delete", lambda fav: True)
    qtbot.keyClick(favs.fav_list, Qt.Key.Key_Delete)
    assert [f.command for f in favs.favourites.items] == ["b", "c"]


def test_filter_keys(qtbot, favs):
    qtbot.keyClick(favs.fav_list, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert favs.fav_filter.hasFocus()
    qtbot.keyClicks(favs.fav_filter, "c")
    qtbot.keyClick(favs.fav_filter, Qt.Key.Key_Down)
    assert favs.fav_list.hasFocus() and favs.fav_list.currentItem().data(COMMAND) == "c"
    favs.fav_filter.setFocus()
    qtbot.keyClick(favs.fav_filter, Qt.Key.Key_Escape)  # first Esc clears
    assert favs.fav_filter.text() == "" and favs.fav_filter.hasFocus()
    with qtbot.waitSignal(favs.leave_requested):
        qtbot.keyClick(favs.fav_filter, Qt.Key.Key_Escape)


def test_escape_from_list_and_buttons_leaves(qtbot, favs):
    with qtbot.waitSignal(favs.leave_requested):
        qtbot.keyClick(favs.fav_list, Qt.Key.Key_Escape)
    favs.edit_button.setFocus()
    with qtbot.waitSignal(favs.leave_requested):
        qtbot.keyClick(favs.edit_button, Qt.Key.Key_Escape)


@pytest.mark.parametrize(
    ("key", "mods"),
    [
        (Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier),
        (Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier),
    ],
)
def test_menu_key_opens_the_row_menu(qtbot, favs, monkeypatch, key, mods):
    shown = []
    monkeypatch.setattr(
        favs, "popup_menu", lambda menu, pos: shown.append([a.text() for a in menu.actions()])
    )
    favs.fav_list.setCurrentRow(1)
    qtbot.keyClick(favs.fav_list, key, mods)
    assert len(shown) == 1 and "Edit…" in shown[0]
