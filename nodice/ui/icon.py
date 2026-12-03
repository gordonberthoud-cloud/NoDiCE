"""Gordon's NoDiCE icon on every window -- main window, popups and messageboxes.

customtkinter's CTkToplevel puts its own default icon on a popup ~200 ms after
it opens, overriding whatever was set earlier. So popups re-apply ours a little
after that. The main window also registers the icon as the *default* for all
windows, which makes plain tkinter messageboxes inherit it.
"""

import os
import sys


def _assets_dir():
    # Packaged .exe: PyInstaller unpacks bundled data into sys._MEIPASS.
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "assets")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets")


ICON_PATH = os.path.join(_assets_dir(), "nodice.ico")


def _set(win, default=False):
    try:
        if os.path.exists(ICON_PATH):
            if default:
                win.iconbitmap(default=ICON_PATH)
            else:
                win.iconbitmap(ICON_PATH)
    except Exception:
        pass


def apply_main_icon(root):
    """Main window: set the icon and make it the default for every child window."""
    _set(root, default=True)
    _set(root)


def apply_popup_icon(win):
    """Popup (CTkToplevel): set now and again after customtkinter's override."""
    _set(win)
    try:
        win.after(250, lambda: _set(win))
    except Exception:
        pass
