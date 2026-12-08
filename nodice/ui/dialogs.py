"""Themed message/confirm dialogs that follow NoDiCE's light/dark appearance.

tkinter's messagebox draws native OS boxes that stay white in dark mode and
don't match the app. These are drop-in replacements built from CustomTkinter
widgets, so they theme themselves and look like the rest of NoDiCE. The API
mirrors tkinter.messagebox (title first, message= and parent= keywords), so
call sites can switch by importing this module as `messagebox`.

Return values match messagebox: showinfo/showwarning/showerror -> "ok";
askyesno/askokcancel -> bool; askyesnocancel -> True (yes) / False (no) /
None (cancel). Closing the window or pressing Escape gives the cancel-ish
value (the last button), so a dismissed dialog never reads as a "yes".
"""

import customtkinter as ctk

from . import theme


def _run(parent, title, message, buttons, default_index):
    """Show a modal dialog. `buttons` is [(label, value, kind), ...] left to
    right; `default_index` is the value returned if the window is closed."""
    top = ctk.CTkToplevel(parent) if parent is not None else ctk.CTkToplevel()
    top.title(title or "")
    top.resizable(False, False)
    try:
        from .icon import apply_popup_icon
        apply_popup_icon(top)
    except Exception:
        pass
    result = {"v": buttons[default_index][1]}

    frame = ctk.CTkFrame(top, corner_radius=0)
    frame.pack(fill="both", expand=True)
    if title:
        ctk.CTkLabel(frame, text=title, font=ctk.CTkFont(size=15, weight="bold"),
                     anchor="w", justify="left").pack(fill="x", padx=20, pady=(18, 4))
    ctk.CTkLabel(frame, text=message or "", wraplength=440, justify="left",
                 anchor="w").pack(fill="x", padx=20, pady=(0, 14))

    row = ctk.CTkFrame(frame, fg_color="transparent")
    row.pack(fill="x", padx=16, pady=(0, 16))

    def choose(value):
        result["v"] = value
        try:
            top.grab_release()
        except Exception:
            pass
        top.destroy()

    # Buttons right-aligned, affirmative last (rightmost).
    for label, value, kind in buttons:
        colors = {"affirm": (theme.BLUE, theme.BLUE_HOVER),
                  "danger": (theme.RED, theme.RED_HOVER),
                  "plain": (("gray70", "gray30"), ("gray60", "gray40"))}[kind]
        ctk.CTkButton(row, text=label, width=max(96, 8 * len(label) + 24), fg_color=colors[0], hover_color=colors[1],
                      command=lambda v=value: choose(v)).pack(side="right", padx=6)

    top.bind("<Escape>", lambda _e: choose(buttons[default_index][1]))
    top.protocol("WM_DELETE_WINDOW", lambda: choose(buttons[default_index][1]))

    top.update_idletasks()
    if parent is not None:
        try:
            top.transient(parent)
            x = parent.winfo_rootx() + (parent.winfo_width() - top.winfo_width()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - top.winfo_height()) // 3
            top.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass
    try:
        top.grab_set()
    except Exception:
        pass
    top.focus_set()
    top.wait_window()
    return result["v"]


def showinfo(title=None, message=None, parent=None, **_kw):
    _run(parent, title, message, [("OK", "ok", "affirm")], 0)
    return "ok"


def showwarning(title=None, message=None, parent=None, **_kw):
    _run(parent, title, message, [("OK", "ok", "affirm")], 0)
    return "ok"


def showerror(title=None, message=None, parent=None, **_kw):
    _run(parent, title, message, [("OK", "ok", "danger")], 0)
    return "ok"


def askyesno(title=None, message=None, parent=None, **_kw):
    return _run(parent, title, message,
                [("No", False, "plain"), ("Yes", True, "affirm")], 0)


def askokcancel(title=None, message=None, parent=None, **_kw):
    return _run(parent, title, message,
                [("Cancel", False, "plain"), ("OK", True, "affirm")], 0)


def askyesnocancel(title=None, message=None, parent=None, **_kw):
    # Cancel -> None (abort), No -> False, Yes -> True. Closing = Cancel.
    return _run(parent, title, message,
                [("Cancel", None, "plain"), ("No", False, "plain"), ("Yes", True, "affirm")], 0)


def askaction(title=None, message=None, parent=None, action="OK", **_kw):
    """Cancel / <action>: True if the action button was clicked. Closing = Cancel."""
    return _run(parent, title, message,
                [("Cancel", False, "plain"), (action, True, "affirm")], 0)


def askchoice(title=None, message=None, parent=None, choices=(), **_kw):
    """Cancel plus one button per (label, value); returns the value or None."""
    buttons = [("Cancel", None, "plain")] + [(lbl, val, "affirm") for lbl, val in choices]
    return _run(parent, title, message, buttons, 0)
