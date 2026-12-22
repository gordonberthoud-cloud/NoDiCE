"""Where popups open.

The first time a popup opens it is centred over the NoDiCE main window, on
whatever monitor that window is on. When it closes, its position (and, for
popups you can resize, its size) is remembered in settings under its own key,
so next time it reopens where you left it. If that spot is no longer on any
connected monitor (a screen was unplugged), it falls back to centring over the
main window again.
"""

import re
import sys

SETTINGS_KEY = "popup_pos"


def _find_settings(widget):
    """The app's Settings object, found by walking up from the popup."""
    w = widget
    while w is not None:
        s = getattr(w, "settings", None)
        if s is not None and hasattr(s, "get") and hasattr(s, "save"):
            return s
        w = getattr(w, "master", None)
    return None


def _saved(settings, key):
    if settings is None:
        return None
    table = settings.get(SETTINGS_KEY)
    entry = table.get(key) if isinstance(table, dict) else None
    if not isinstance(entry, dict):
        return None
    try:
        return {k: int(entry[k]) for k in ("x", "y", "w", "h") if k in entry}
    except (TypeError, ValueError):
        return None


def _on_a_monitor_windows(x, y):
    import ctypes
    from ctypes import wintypes
    pt = wintypes.POINT(int(x), int(y))
    MONITOR_DEFAULTTONULL = 0
    user32 = ctypes.windll.user32
    user32.MonitorFromPoint.restype = ctypes.c_void_p
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    return bool(user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONULL))


def on_screen(top, x, y):
    """True if the point (x, y) is on a connected monitor."""
    if sys.platform == "win32":
        try:
            return _on_a_monitor_windows(x, y)
        except Exception:
            pass
    try:
        vx, vy = top.winfo_vrootx(), top.winfo_vrooty()
        vw = top.winfo_vrootwidth() or top.winfo_screenwidth()
        vh = top.winfo_vrootheight() or top.winfo_screenheight()
    except Exception:
        return False
    return vx <= x < vx + vw and vy <= y < vy + vh


def centre_over(top, parent, third=False):
    """Position `top` centred over `parent`'s window (a third of the way down
    when `third`, which suits short message boxes)."""
    owner = parent.winfo_toplevel()
    top.update_idletasks()
    w = max(top.winfo_width(), top.winfo_reqwidth())
    h = max(top.winfo_height(), top.winfo_reqheight())
    x = owner.winfo_rootx() + (owner.winfo_width() - w) // 2
    y = owner.winfo_rooty() + (owner.winfo_height() - h) // (3 if third else 2)
    # A popup taller than the main window must not push its title bar off the
    # top of the screen: line it up with the main window's top instead.
    if not on_screen(top, x + 40, y + 12):
        y = owner.winfo_rooty()
    return x, y


def _is_resizable(top):
    """Can the user resize this popup? Asked straight from Tk on purpose.

    CustomTkinter's own resizable() re-colours the Windows title bar 10 ms
    after EVERY call, even a plain question, by hiding and re-showing the
    window. That fires <Configure>, and calling it from the move tracker below
    started an endless hide/show loop that froze NoDiCE (v0.5.9, Sleep test).
    """
    try:
        flags = top.tk.splitlist(top.tk.call("wm", "resizable", top._w))
        return any(str(f) not in ("0", "False", "false") for f in flags)
    except Exception:
        return False


def _snapshot(top, resizable=False):
    """Where the popup is now: {"x", "y"} plus unscaled {"w", "h"} if it is
    resizable. None if it isn't showing."""
    try:
        if not (top.winfo_exists() and top.winfo_viewable()):
            return None
        m = re.search(r"\+(-?\d+)\+(-?\d+)$", top.wm_geometry())
        if m:
            entry = {"x": int(m.group(1)), "y": int(m.group(2))}
        else:
            entry = {"x": int(top.winfo_x()), "y": int(top.winfo_y())}
        if resizable:
            size = top.geometry().split("+")[0].split("-")[0]  # CTk: unscaled size
            if "x" in size:
                w, h = size.split("x")
                entry["w"], entry["h"] = int(w), int(h)
        return entry
    except Exception:
        return None


def remember(settings, key, entry):
    """Save one popup's spot in settings."""
    if settings is None or not entry:
        return
    try:
        table = settings.get(SETTINGS_KEY)
        table = dict(table) if isinstance(table, dict) else {}
        table[key] = dict(entry)
        settings.set(SETTINGS_KEY, table)
        settings.save()
    except Exception:
        pass


def _keep_in_front(top, parent):
    """Tie the popup to NoDiCE's window (so Windows never puts it behind it)
    and, once CustomTkinter has finished hiding and re-showing it to colour
    the title bar and set its icon (~200 ms), make sure it is showing and on
    top. A popup left hidden while it holds the grab looked like NoDiCE had
    frozen (Gordon, Add from A2L, v0.5.12)."""
    try:
        owner = parent.winfo_toplevel() if parent is not None else None
        # Not for popups you can resize (A2L picker): on Windows a tied
        # window loses its maximise button.
        if owner is not None and owner is not top and not _is_resizable(top) and not top.wm_transient():
            top.wm_transient(owner)
    except Exception:
        pass

    def front():
        try:
            if not top.winfo_exists():
                return
            if top.state() in ("withdrawn", "iconic"):
                top.deiconify()
            top.lift()
            # Leave the cursor alone if it's already in one of this popup's
            # boxes; otherwise put it in the box the popup wants (`first_focus`).
            now = top.focus_get()
            if now is None or now is top or now.winfo_toplevel() is not top:
                top.focus_force()
                first = getattr(top, "first_focus", None)
                if first is not None:
                    first.focus_set()
        except Exception:
            pass

    for ms in (300, 800):
        try:
            top.after(ms, front)
        except Exception:
            pass


def place(top, parent, key, third=False):
    """Open `top` at its remembered spot, or centred over the main window.
    Also arranges for its spot to be remembered when it closes."""
    settings = _find_settings(parent) if parent is not None else None
    if settings is None:
        try:
            from ..settings import Settings
            settings = Settings()
        except Exception:
            settings = None
    saved = _saved(settings, key)
    resizable = _is_resizable(top)
    try:
        top.update_idletasks()
        if saved and "x" in saved and "y" in saved and on_screen(top, saved["x"] + 40, saved["y"] + 12):
            if "w" in saved and "h" in saved and resizable:
                top.geometry(f"{saved['w']}x{saved['h']}+{saved['x']}+{saved['y']}")
            else:
                top.geometry(f"+{saved['x']}+{saved['y']}")
        elif parent is not None:
            x, y = centre_over(top, parent, third)
            top.geometry(f"+{x}+{y}")
        top.lift()
    except Exception:
        pass
    _keep_in_front(top, parent)

    if settings is not None and not getattr(top, "_nodice_placement_hooked", False):
        top._nodice_placement_hooked = True
        # Track the spot as it moves (by the time the window is destroyed its
        # position can no longer be read), then save it once when it closes,
        # however it was closed (button, Escape or the window's X).
        last = {"spot": _snapshot(top, resizable)}

        def moved(event):
            if event.widget is top:
                spot = _snapshot(top, resizable)
                if spot:
                    last["spot"] = spot

        def closed(event):
            if event.widget is top and not getattr(top, "_nodice_pos_saved", False):
                top._nodice_pos_saved = True
                remember(settings, key, last["spot"])

        top.bind("<Configure>", moved, add="+")
        top.bind("<Destroy>", closed, add="+")
