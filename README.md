> [!WARNING]
> **Vibe-coded project.** This repository was written mainly by AI agents and has not been thoroughly reviewed, tested or audited. It may contain bugs or security issues. Use it at your own risk. No warranty, no liability. See the [organisation disclaimer](https://github.com/jarin-ai) for details.

# lssm-py

[![Latest release](https://img.shields.io/github/v/release/jarin-ai/lssm-py?sort=semver)](https://github.com/jarin-ai/lssm-py/releases)
[![License: MIT](https://img.shields.io/github/license/jarin-ai/lssm-py)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](#requirements)
[![GTK 4](https://img.shields.io/badge/GTK-4-4A86CF?logo=gtk&logoColor=white)](#gtk-or-qt)
[![Qt 6](https://img.shields.io/badge/Qt-6-41CD52?logo=qt&logoColor=white)](#gtk-or-qt)
[![Platform: Linux with systemd](https://img.shields.io/badge/platform-Linux%20%7C%20systemd-FCC624?logo=linux&logoColor=black)](#requirements)

A desktop app (Python, **GTK 4 or Qt 6**) for monitoring, managing, and inspecting `systemd` services, and for registering and running your own shell scripts. It is a graphical port of [lssm-tui:](https://github.com/jarin-ai/lssm-tui) (`service_manager.sh`). It reads and writes the same config files and the same audit log format, so you can use both tools side by side.

![Services view (GTK, light theme): pinned services on top, live CPU / memory / PID columns, details panel and action bar](docs/screenshots/services.png)

## Screenshots

| | |
|---|---|
| ![Scripts view with registered user scripts](docs/screenshots/scripts.png) | ![A script running in the embedded terminal, with its exit code reported](docs/screenshots/script-run.png) |
| **Scripts view**: your own shell scripts, ready to run or run as admin | **Script run**: output in an embedded interactive terminal (VTE), with the exit code |
| ![Journal viewer showing journalctl output for a service](docs/screenshots/journal.png) | ![Services view in the dark theme](docs/screenshots/services-dark.png) |
| **Journal viewer**: `journalctl -u` with adjustable line count and *Follow* mode | **Dark theme**: Follow System, Light, or Dark from the main menu |

## Features

| Feature | lssm-tui | lssm-py |
|---|---|---|
| Service list | Enabled and disabled non-template `.service` units, with pinned services on top | Same. Pinned services are sorted alphabetically, marked with a pin icon, and separated from the rest by a labeled divider row |
| Service actions | Start/stop, restart, enable/disable through `systemctl`, or `sudo systemctl` when not root | Same buttons in the bottom action bar and in the right-click menu. Privileges come from polkit (your desktop's password dialog), with a `pkexec` fallback. Runs in the background, so the UI never freezes |
| Confirmation before `stop` / `disable` | `[y/N]` prompt | Dialog |
| Live metrics | CPU %, memory, and PID in the info bar (toggle with `d`) | CPU, memory, and PID columns (toggle with `d`), plus a details panel showing description, state, and metrics together. They cover the whole service with its child processes: CPU is the use since the last refresh (100 % = one core), memory is what systemd counts, file cache included. Optional auto-refresh every 5 s |
| Inspection | Modals for `journalctl -u` (last 30 lines) and `systemctl status` | Resizable viewers with reload (F5), adjustable journal line count, a *Follow* mode (scroll up to pause at a line, back to the end to follow again), and error/warning highlighting |
| User scripts | Add, remove, and run `.sh` files stored in `scripts.conf` | Add with a file chooser, edit (including rename), remove. Missing files are flagged. Scripts run in an embedded **interactive terminal** (VTE), with the exit code reported and Stop / Run Again buttons. **Run as Admin** (Shift+Enter) runs a script as root through `sudo`, which asks for your password in that terminal |
| Search | `f`: case-insensitive filter on name and description/path | Search bar (`f`, `/`, Ctrl+F) that filters both views live |
| Clear config and logs | `c`, with a prompt | Same. The dialog lists the exact files that will be deleted |
| Audit log | `[time] ACTION=… TARGET=… RESULT=… DETAILS=…` | Identical format and file |
| GUI toolkit | n/a | **GTK** or **Qt**, chosen under *Toolkit* in the main menu. The choice takes effect at the next start (*Restart Application* in the same menu switches right away), and only the chosen toolkit is loaded (see [GTK or Qt](#gtk-or-qt)) |
| Theme | Follows the terminal | **Follow System**, **Light**, or **Dark** in the main menu. With GTK, *Follow System* uses the desktop's GTK theme and also honors the desktop-wide dark style preference (XDG portal `color-scheme`, as on GNOME 42+). *Light* and *Dark* use the theme's light or dark variant, switching to a sibling theme such as `Mint-Y-Dark-Orange` when the theme has no built-in dark stylesheet. Qt handles this differently (see [GTK or Qt](#gtk-or-qt)) |
| Remembered settings | None | Toolkit, theme, resource columns, auto-refresh, journal line count, and window size / maximized state are saved to `lssm-gui.conf` and restored at the next start (see [Settings file](#settings-file)) |
| Help | `h` cheat sheet | Keyboard Shortcuts window (`h`, F1) and an About dialog showing the paths in use |

## Requirements

- Linux with systemd (`systemctl`, `journalctl`)
- Python ≥ 3.10 with **either** PyGObject and GTK 4 (4.0 or newer) **or** a Qt 6 binding (PyQt6 or PySide6). Only the toolkit you use needs to be installed.
- GTK only, optional but recommended: VTE for GTK 4 (typelib `Vte-3.91`, VTE ≥ 0.70), for interactive script runs. Without it, script output is still streamed, but scripts can't read input. (The Qt frontend doesn't need it; see [GTK or Qt](#gtk-or-qt).)
- polkit (and `pkexec`), for starting, stopping, enabling, and disabling services as a normal user
- `sudo`, for running scripts as administrator (with GTK, VTE as well). Not needed when the app itself runs as root.

On Debian/Ubuntu, for GTK:

```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-vte-3.91
```

for Qt:

```bash
sudo apt install python3-pyqt6
```

On Fedora, for GTK:

```bash
sudo dnf install python3-gobject gtk4 vte291-gtk4
```

for Qt:

```bash
sudo dnf install python3-pyqt6
```

## Running

```bash
./lssm-gui
```

or

```bash
python3 -m lssm
```

## Installing as a package

`packaging/build.sh` builds native packages into `dist/`. Both are architecture-independent (`all` / `noarch`). They install the app to `/usr/share/lssm-py`, the `lssm-gui` command to `/usr/bin`, and a menu entry. The toolkit, VTE, polkit, and `sudo` come from the distribution as dependencies, so the package installs them for you.

| Command | Output | Build requirement |
|---|---|---|
| `packaging/build.sh deb` | `lssm-gui_<version>-1_all.deb` for Debian, Ubuntu, Mint | `dpkg-deb` (always present on Debian-based systems) |
| `packaging/build.sh rpm` | `lssm-gui-<version>-1.noarch.rpm` for Fedora, RHEL 10, openSUSE | `rpmbuild`: `sudo dnf install rpm-build python3-devel desktop-file-utils` on Fedora, or `sudo apt install rpm` on Debian/Ubuntu |
| `packaging/build.sh` | both | both |

The version comes from `__version__` in `lssm/__init__.py`. `PKG_RELEASE` and `MAINTAINER` (`Name <email>`, the default comes from `git config`) override the package revision and the `.deb` maintainer. The RPM build also runs the unit tests. Build the RPM on Fedora to get precompiled bytecode; on other hosts the package works the same but compiles at each start.

Install with (`<version>` is the one you built):

```bash
sudo apt install ./dist/lssm-gui_<version>-1_all.deb
```

```bash
sudo dnf install ./dist/lssm-gui-<version>-1.noarch.rpm
```

Both packages pull in the GTK frontend by default. Use `sudo apt install python3-pyqt6` or `sudo dnf install python3-pyqt6` to add Qt. Uninstall with `sudo apt remove lssm-gui` or `sudo dnf remove lssm-gui`.

### Command-line options

These match `service_manager.sh`:

| Option | Meaning |
|---|---|
| `--no-log`, `--nn-log` | Disable audit logging |
| `--config PATH` | Pinned services file (default `~/.config/service_manager/services.conf`) |
| `--log PATH` | Audit log (default `~/.local/share/service_manager/service_manager.log`) |
| `--scripts PATH` | Scripts file. A directory means `DIR/scripts.conf` (default: `scripts.conf` next to the services config) |
| `--toolkit gtk\|qt` | GUI toolkit for this run only, overriding the saved *Toolkit* setting (not in lssm-tui) |
| `-h`, `--help` | Help, including the keyboard shortcuts |

When the app runs under `sudo`, the files are resolved in the home directory of the invoking user (`$SUDO_USER`), as in the TUI.

### Settings file

GUI settings are saved to `lssm-gui.conf`, in the same folder as the pinned services file: `~/.config/service_manager/lssm-gui.conf` by default, or next to the file given with `--config`. lssm-tui doesn't use this file. Each change is written right away; window size is saved when the window closes. *Clear Config & Logs* leaves it in place.

```ini
toolkit=gtk             # gtk | qt (read at startup)
theme=system            # system | light | dark
show_resources=true     # CPU / Memory / PID columns
auto_refresh=false      # refresh services every 5 s
journal_lines=30        # default line count in the journal viewer (10 to 10000)
window_width=1040
window_height=680
window_maximized=false
```

Missing or invalid values fall back to the defaults shown above.

### GTK or Qt

The app has two frontends with the same features, layout, and keyboard shortcuts: one built with GTK 4, one with Qt 6. Pick one under **Toolkit** in the main menu. The choice is saved as `toolkit=` in `lssm-gui.conf` and read once at startup, so it takes effect when you restart the app: **Restart Application**, below the toolkit choice, does that in one step (it asks first if scripts are still running, and keeps your command-line options except `--toolkit`). Only the chosen toolkit is imported: a Qt session never loads GTK, and a GTK session never loads Qt. `--toolkit` overrides the setting for a single run.

![The same services view in the Qt frontend](docs/screenshots/qt-services.png)

If the saved toolkit isn't installed, the app starts with the other one, prints a warning, and shows it in the status bar, so the menu stays reachable and you can switch back. An explicit `--toolkit` is never replaced: if that toolkit is missing, the app exits with an error.

The Qt frontend uses PyQt6, or PySide6 if PyQt6 is missing. Set `QT_API=pyside6` to prefer PySide6. Differences between the two:

- **Theme.** In Qt, *Light* and *Dark* use the Fusion style with a light or dark palette. *Follow System* uses the platform style, and switches to the dark palette when the desktop prefers a dark appearance (Qt 6.5+ color scheme, or the GTK desktop settings read with `gsettings`).
- **Script runs.** Qt has no VTE. Scripts run on a pseudo-terminal shown as plain text: they can read input, and `sudo` can ask for the password, but colors and full-screen programs (such as `top` or `vim`) are not supported. Ctrl+C in the run window interrupts the script; use Ctrl+Shift+C and Ctrl+Shift+V to copy and paste.

### Desktop launcher (optional)

The packages install a menu entry. When running from a checkout, save the following as `~/.local/share/applications/io.github.lssm.ServiceManager.desktop`, replacing the path. The file name must match the app ID so that Wayland compositors link the window to the entry:

```ini
[Desktop Entry]
Type=Application
Name=Linux systemctl manager
Comment=Manage systemd services and user scripts
Exec=/path/to/lssm-py/lssm-gui
Icon=preferences-system
Categories=System;Monitor;
```

## Keyboard shortcuts

Single-letter shortcuts work whenever the text cursor is not in a text field.

| Key | Action |
|---|---|
| `s` | Switch between the Services and Scripts views |
| `f`, `/`, Ctrl+F | Search. Enter keeps the filter and returns to the list. Esc clears it |
| `Esc` | Clear the search filter |
| `r`, F5 | Refresh the systemd cache / reload scripts |
| `d` | Show or hide the CPU / Memory / PID columns |
| `a` | Pin the service / add a script |
| `x`, Delete | Unpin the service / remove the script |
| Enter, double-click | Service: show `systemctl status`. Script: run it |
| Shift+Enter | Run the script as administrator (`sudo`) |
| Ctrl+Enter | Start or stop the service |
| Ctrl+R | Restart the service |
| Ctrl+E | Enable or disable the service |
| `j` / `i` | Journal logs / status of the service |
| `c` | Clear config and audit log |
| `p` | Focus the view switcher |
| `h`, F1 | Keyboard shortcuts |
| `q`, Ctrl+Q | Quit |
| Menu, Shift+F10, right-click | Context menu |

## Project layout

```
lssm-gui            launcher script
docs/screenshots/   images used in this README
packaging/
  build.sh          builds the .deb and .rpm into dist/
  install.sh        installs the files into a staging root (shared by both packages)
  lssm-gui.spec     RPM spec
  io.github.lssm.ServiceManager.desktop   menu entry
lssm/
  config.py         CLI parsing and config/log path resolution
  toolkits.py       toolkit names, availability checks, restart command (imports no toolkit)
  prefs.py          GUI settings file (lssm-gui.conf) and theme-variant lookup (no GUI)
  fsutil.py         reads and safely replaces config files; keeps them owned by the user under sudo
  audit.py          audit log (same format as lssm-tui)
  services.py       systemctl queries, pinned services, actions (no GUI)
  refresh.py        queue for the background service queries (no GUI)
  scripts.py        scripts.conf parsing and editing (no GUI)
  windowlogic.py    main window behaviour shared by both frontends
  scriptslogic.py   the part of it for the scripts view
  windowhooks.py    what each main window provides for it
  runlogic.py       script run window behaviour shared by both frontends
  dialoglogic.py    log viewer and script editor behaviour shared by both frontends
  uicommon.py       colours, shortcut table, messages, log highlighting shared by both frontends
  termtext.py       terminal output interpreter for the Qt script runner (no GUI)
  gtk/app.py        Gtk.Application: accelerators, CSS, shortcuts, about
  gtk/window.py     main window (services and scripts views)
  gtk/listview.py   the list of both views: columns, selection, context menu
  gtk/dialogs.py    confirm, log/status viewer, script editor, script runner (VTE)
  gtk/theme.py      applies the light / dark / system theme to GTK
  qt/compat.py      picks PyQt6 or PySide6
  qt/app.py         QApplication start-up
  qt/window.py      main window (services and scripts views)
  qt/dialogs.py     confirm, log/status viewer, script editor, pty script runner
  qt/theme.py       applies the light / dark / system theme to Qt
tests/
  test_core.py      unit tests for the non-GUI core
  test_qt.py        the real Qt windows, without a display (skipped without Qt)
  test_gtk.py       the real GTK windows, never shown (skipped without GTK 4 or a display)
```

Tests:

```bash
python3 -m unittest discover -s tests -t .
```

## Differences from the TUI

- Pressing Enter on a service opens its status instead of running the highlighted action button. Actions are explicit buttons with shortcuts, which makes accidental stops less likely.
- Removing a script from the list asks for confirmation. The script file itself is never deleted.
- Service actions that are dismissed at the password prompt, or that you are not allowed to do, are logged with `RESULT="CANCELLED"` (systemctl reports both the same way). Actions still running when the app closes are logged with `RESULT="UNKNOWN"`.
- Scripts can also be run as administrator (`sudo`). The run is logged as a normal `SCRIPT_RUN` entry with `(as root via sudo)` appended to `DETAILS`. Stop sends Ctrl+C to the terminal, because a normal user cannot signal the root-owned `sudo` process directly.
- Stop first asks a script to quit (SIGTERM). A script that is still running 5 seconds later is killed, except one that runs as administrator.

## License

MIT. See [LICENSE](LICENSE).
