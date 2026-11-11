# ⌨️ Keyboard shortcuts

Everything in somaari-terminal works without a mouse. Type `help` in the app for a short version. For
the rest of the app, see the [guide](GUIDE.md).

Keys are grouped by where the keyboard focus is. Window-wide keys work wherever the focus is in
the main window. They don't work while a dialog is open.

- [Window-wide](#window-wide)
- [Command box](#command-box)
- [While a command is running](#while-a-command-is-running)
- [Output area](#output-area)
- [Side panel: History and Favourites](#side-panel-history-and-favourites)
- [Dialogs](#dialogs)
- [Keyboard-only walkthrough](#keyboard-only-walkthrough)

## Window-wide

| Keys | Does |
|---|---|
| **Alt+R** | Run what is in the command box (the **R**un button) |
| **Alt+S** | Stop the running command (the **S**top button) |
| **Ctrl+,** or **Alt+T** | Open Se**t**tings |
| **Alt+A** | Show **A**bout: version, developer and debug info (the About button) |
| **F1** | Show `help` |
| **Ctrl+B** or **Alt+P** | Show or hide the side **P**anel (remembered after a restart) |
| **Ctrl+1** | Go to the command box |
| **Ctrl+2** | Go to the History list (opens the panel if it is hidden) |
| **Ctrl+3** | Go to the Favourites list (opens the panel if it is hidden) |
| **Ctrl+4** | Go to the output area (a caret appears; select and copy from the keyboard) |
| **F6** / **Shift+F6** | Cycle command box → output → side panel (if shown) → back |

Buttons show their Alt key as an underlined letter. Hover over a button to see all its keys.

## Command box

| Keys | Does |
|---|---|
| **Enter** | Run the line |
| **Up** / **Down** | Previous / next command from history |
| **Tab** | Complete a command, file or folder name |
| **Ctrl+C** | Stop the running command |
| **Ctrl+L** | Clear the output |
| **Ctrl+D** | On an empty line: close the window. Otherwise: delete the character after the cursor |
| **Ctrl+Shift+C** | Copy the selected text |
| **Ctrl+Shift+V** | Paste (several lines are joined into one) |
| **1**–**9** | On an empty line, while a list of choices is shown: pick that choice |
| **Alt+E** | Put the AI's last proposed command into the box so you can edit it |

Tab is used for completion, so it does not move focus out of the command box. Use **F6** or
**Ctrl+2**/**Ctrl+3**/**Ctrl+4** to leave it.

## While a command is running

Commands such as `sudo` or `read` can ask for input. While a command runs, the command box sends
what you type to that command.

| Keys | Does |
|---|---|
| **Enter** | Send the line to the running command (a password is masked and never saved) |
| **Ctrl+D** | On an empty line: end of input for the command |
| **Ctrl+C** or **Alt+S** | Stop the command |

Up/Down recall and Tab completion are off while a command runs. Side-panel rows are not inserted
or run, so a favourite can't be typed into the running program by accident.

## Output area

| Keys | Does |
|---|---|
| **Arrows**, **Home** / **End**, **Ctrl+Left** / **Ctrl+Right** | Move the caret |
| **Page Up** / **Page Down**, **Ctrl+Home** / **Ctrl+End** | Move a page / to the top or bottom |
| **Shift** + any of the above | Extend the selection |
| **Ctrl+A** | Select all |
| **Ctrl+C**, **Ctrl+Insert** or **Ctrl+Shift+C** | Copy the selection. Ctrl+C with nothing selected does nothing: it never stops a command from here |
| **Esc** or **Ctrl+1** | Back to the command box |
| Any printable key | Goes to the command box |

New output does not clear or move your selection. While a command runs, typed characters still go to
the command box.

## Side panel: History and Favourites

Get here with **Ctrl+2** (History), **Ctrl+3** (Favourites) or **F6**.

### Anywhere in the panel

| Keys | Does |
|---|---|
| **Tab** / **Shift+Tab** | Move between the filter box, the list and the buttons |
| **Ctrl+Tab**, **Ctrl+Page Down** / **Ctrl+Page Up** | Switch between History and Favourites |
| **Esc** | Back to the command box |

### In a list

| Keys | Does |
|---|---|
| **Up** / **Down**, **Home** / **End** | Move through the commands |
| **Enter** | Run the command. It goes through the same safety checks and confirmation as a typed command |
| **Shift+Enter** | Put the command in the command box (to edit it first) and go there |
| **Menu** key or **Shift+F10** | Open the row's menu: Run, Insert, Copy, ★ options |
| **Ctrl+F** | Go to the filter box |

### History list

| Keys | Does |
|---|---|
| **Insert** or **\*** | Add the command to Favourites, or remove it (★ / ☆) |

### Favourites list

| Keys | Does |
|---|---|
| **Insert** | Add a new favourite |
| **F2** | Edit the selected favourite |
| **Delete** | Delete the selected favourite (asks first) |
| **Ctrl+Up** / **Ctrl+Down** | Move the favourite up / down |

### Filter box

| Keys | Does |
|---|---|
| **Down** | Go to the list (to the first matching row) |
| **Esc** | Clear the filter; if it is already empty, go back to the command box |

## Dialogs

| Dialog | Keys |
|---|---|
| **Run this command?** (confirmation) | **Alt+R** runs once · **Alt+C** or **Esc** cancels · **Enter** cancels (it never approves) · **Space** presses the focused button |
| **Blocked** command | **Alt+C**, **Esc** or **Enter** closes. There is no way to run it |
| **Add / Edit favourite** | **Tab** between Name and Command · **Enter** saves · **Esc** cancels |
| **Delete favourite?** | **Alt+Y** deletes · **Esc** or **Enter** keeps it (No is the default) |
| **Settings** | **Tab** between fields · **Ctrl+Tab** between tabs · **Space** ticks a box · **Enter** saves · **Esc** cancels |

## Command-line mode

[Command-line mode](GUIDE.md#command-line-mode-ssh-no-display) (`--cli`, or SSH with no
display) has no window, so none of the keys above apply. The prompt uses your terminal and
readline's usual keys.

| Key | Action |
|---|---|
| **Enter** | Run the line |
| **Up** / **Down** | Step through history |
| **Ctrl+R** | Search history as you type (**Ctrl+R** again for the next match, **Enter** to take it) |
| **Tab** | Complete a command or path; press it twice to list the choices |
| **Ctrl+A** / **Ctrl+E** | Start / end of the line |
| **Ctrl+W** / **Ctrl+U** / **Ctrl+K** | Delete the word before the cursor / to the start / to the end |
| **Ctrl+C** | At the prompt: clear the line. While a command runs: stop it. While the AI is thinking: cancel the wait |
| **Ctrl+D** | On an empty line: leave. While a command runs: end of input for that command |
| a number, then **Enter** | Pick from a numbered list of choices (**Enter** alone cancels) |
| **y** then **Enter** | Approve a command that asks `Run this? [y/N]` (anything else cancels) |

History and Favourites are commands there: `history [N]`, `!N`, and `fav` (see the guide).

## Keyboard-only walkthrough

1. Type `ls` and press **Enter**. It appears at the top of History.
2. Press **Ctrl+2**, then **Insert** to make it a favourite.
3. Press **Ctrl+3**, then **F2** to give it a name, and **Enter** to save.
4. Press **Ctrl+Down** to move it down the list. Press **Enter** to run it, or **Shift+Enter** to
   edit it first.
5. Press **Esc** (or **Ctrl+1**) to get back to the command box.
6. Press **Ctrl+4**, move with the arrows, select lines with **Shift+Down**, copy with
   **Ctrl+Shift+C**, press **Esc**, then **Ctrl+Shift+V** to paste the text into the command box.
7. Press **Alt+P** to hide the panel and **Alt+P** again to bring it back.

The keys are the same in the dark and light themes. The focused part of the window always has a
coloured border.
