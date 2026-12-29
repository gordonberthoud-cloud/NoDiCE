"""Small building blocks shared by the pages: a drag bar between two areas, a
button with a dropdown part, dropdown menus, page headings and cards."""

import tkinter as tk

import customtkinter as ctk

from . import theme
from .treeutil import autohide

GRIP_H = 14
PANES_KEY = "pane_heights"        # settings: {pane name: height}


# -- headings, cards, rows -------------------------------------------------------
def heading(parent, title, sub="", padx=18):
    """A page's title and one-line description. Returns (row, subtitle label);
    the row has space on its right for something else."""
    row = ctk.CTkFrame(parent, fg_color="transparent")
    row.pack(fill="x", padx=padx, pady=(14, 0))
    left = ctk.CTkFrame(row, fg_color="transparent")
    left.pack(side="left", fill="x", expand=True)
    ctk.CTkLabel(left, text=title, height=26, font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w")
    label = ctk.CTkLabel(left, text=sub, height=20, text_color=theme.MUTED, justify="left", anchor="w")
    label.pack(anchor="w")
    return row, label


def card(parent, title, sub=""):
    """A titled box. Returns (box, subtitle label or None); place the box yourself."""
    box = ctk.CTkFrame(parent, corner_radius=10, fg_color=theme.CARD)
    ctk.CTkLabel(box, text=title, font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=14, pady=(8, 0))
    label = None
    if sub:
        label = ctk.CTkLabel(box, text=sub, height=20, text_color=theme.MUTED, justify="left", anchor="w")
        label.pack(anchor="w", padx=14)
        wrap_to_width(label, box, 28)
    return box, label


def columns(parent, padx=14, pady=8):
    """Two equal columns, side by side; put cards in with .grid(row=, column=)."""
    cols = ctk.CTkFrame(parent, fg_color="transparent")
    cols.pack(fill="x", padx=padx, pady=pady)
    cols.grid_columnconfigure((0, 1), weight=1, uniform="c")
    return cols


def wrap_to_width(label, container, margin):
    """Wrap a label's text to whatever width its box has now."""
    last = [0]

    def fit(event):
        width = int(event.width / ctk.ScalingTracker.get_widget_scaling(label)) - margin
        if width > 60 and abs(width - last[0]) > 4:
            last[0] = width
            label.configure(wraplength=width)
    container.bind("<Configure>", fit, add="+")


def second_button(parent, text, command, **kw):
    """A plain grey button: the main action of a page is the coloured one."""
    return ctk.CTkButton(parent, text=text, command=command, **dict(theme.SECOND, **kw))


# -- dropdown menus --------------------------------------------------------------
def popup_menu(widget, entries, above=False):
    """Open a menu at `widget`. entries: (label, command), or None for a line."""
    p = theme.pal()
    menu = tk.Menu(widget, tearoff=0, bg=p["tree_bg"], fg=p["tree_fg"], activebackground=p["sel"],
                   activeforeground="white", relief="flat", borderwidth=1, font=theme.table_font(10))
    for entry in entries:
        if entry is None:
            menu.add_separator()
        else:
            menu.add_command(label=f"  {entry[0]}  ", command=entry[1])
    x, y = widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height() + 2
    if above:
        y = widget.winfo_rooty() - menu.winfo_reqheight() - 2
    try:
        menu.tk_popup(x, y)
    finally:
        menu.grab_release()
    return menu


def menu_button(parent, text, entries, **kw):
    """A grey button that opens a dropdown menu."""
    btn = second_button(parent, f"{text} ▾", None, **kw)
    btn.menu_entries = entries
    btn.configure(command=lambda: popup_menu(btn, btn.menu_entries))
    return btn


class SplitButton(ctk.CTkFrame):
    """One button with a ▾ part: click it for the usual thing, or the ▾ for more."""

    def __init__(self, parent, text, command, entries, fg_color=theme.BLUE, hover_color=theme.BLUE_HOVER,
                 width=80, height=30, font=None, above=False,
                 outside=None):
        super().__init__(parent, fg_color="transparent")
        self.menu_entries = entries
        look = dict(fg_color=fg_color, hover_color=hover_color, height=height, font=font)
        # Square corners where the two parts meet.
        outside = outside or self._detect_color_of_master(parent)
        self.main = ctk.CTkButton(self, text=text, width=width, command=command,
                                  background_corner_colors=(outside, fg_color, fg_color, outside), **look)
        self.arrow = ctk.CTkButton(self, text="▾", width=26, command=self.open_menu,
                                   background_corner_colors=(fg_color, outside, outside, fg_color), **look)
        self._above = above
        self.main.pack(side="left")
        self.arrow.pack(side="left", padx=(1, 0))

    def open_menu(self):
        popup_menu(self.main, self.menu_entries, above=self._above)

    def set_main(self, **kw):
        """Change the main part (text, state). Disabling it disables the ▾ too."""
        self.main.configure(**kw)
        if "state" in kw:
            self.arrow.configure(state=kw["state"])


def quiet_scrollbar(frame):
    """A CTkScrollableFrame's scrollbar: slim, and only there when needed."""
    bar = frame._scrollbar
    bar.configure(width=10)
    frame._parent_canvas.configure(yscrollcommand=autohide(bar))

    def still_there():
        # Taken off the grid while its page was hidden, Tk shows it again with
        # the page. Placing and forgetting it really hides it.
        if not bar.grid_info() and bar.winfo_ismapped():
            bar.tk.call("place", bar._w, "-x", -100)
            bar.tk.call("place", "forget", bar._w)
    bar._canvas.bind("<Map>", lambda _e: bar.after_idle(still_there), add="+")


# -- adjustable areas --------------------------------------------------------------
class Grip(ctk.CTkFrame):
    """The little bar you drag up or down. `get_height()` gives the area's height
    now, `set_height(px, final)` is told the new one; double-click calls `reset()`."""

    def __init__(self, parent, get_height, set_height, reset):
        super().__init__(parent, fg_color="transparent", height=GRIP_H, corner_radius=0, cursor="sb_v_double_arrow")
        self._get, self._set, self._reset = get_height, set_height, reset
        self._start = None
        self._bar = ctk.CTkFrame(self, width=64, height=4, corner_radius=2, fg_color=theme.GRIP)
        self._bar.place(relx=0.5, rely=0.5, anchor="center")
        for w in (self, self._bar):
            w.bind("<Button-1>", self._press)
            w.bind("<B1-Motion>", self._drag)
            w.bind("<ButtonRelease-1>", self._drop)
            w.bind("<Double-Button-1>", self._double)
            w.bind("<Enter>", lambda _e: self._bar.configure(fg_color=theme.BLUE))
            w.bind("<Leave>", lambda _e: self._start or self._bar.configure(fg_color=theme.GRIP))

    def _press(self, event):
        self._start = (event.y_root, self._get(), False)

    def _drag(self, event):
        if self._start is None:
            return
        y, height, moved = self._start
        if not moved and abs(event.y_root - y) < 3:
            return
        self._start = (y, height, True)
        self._set(height + y - event.y_root, False)

    def _drop(self, event):
        start, self._start = self._start, None
        self._bar.configure(fg_color=theme.GRIP)
        if start and start[2]:
            self._set(start[1] + start[0] - event.y_root, True)

    def _double(self, _event):
        self._start = None
        self._reset()


def saved_height(settings, key):
    """A remembered area height in unscaled pixels, or None."""
    table = settings.get(PANES_KEY)
    value = table.get(key) if isinstance(table, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def save_height(settings, key, value):
    table = settings.get(PANES_KEY)
    table = dict(table) if isinstance(table, dict) else {}
    if value is None:
        table.pop(key, None)
    else:
        table[key] = int(value)
    settings.set(PANES_KEY, table)
    settings.save()


class SplitPane(ctk.CTkFrame):
    """Two areas, one above the other, with a bar to drag between them.

    Put things in `.top` and `.bottom`. The bottom's height is remembered under
    `key`; until it's dragged (and after a double-click on the bar) the bottom
    gets `default` pixels, or with default=None all the space the top leaves.
    With scroll=True the top scrolls when it doesn't fit.
    """

    MIN_TOP = 70
    MIN_BOTTOM = 60

    def __init__(self, parent, settings, key, default=None, scroll=False, min_default=130):
        super().__init__(parent, fg_color="transparent")
        self._settings, self._key = settings, key
        self._default, self._min_default = default, min_default
        self._height = saved_height(settings, key)
        self._top_px = 0
        self._pending = None
        self.grid_propagate(False)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        if scroll:
            self.top = ctk.CTkScrollableFrame(self, corner_radius=0, fg_color="transparent", width=100, height=50,
                                              scrollbar_button_color=theme.GRIP)
            quiet_scrollbar(self.top)
            self.top.bind("<Configure>", lambda _e: self._soon(), add="+")
        else:
            self.top = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent", height=50)
            self.top.pack_propagate(False)
        self.top.grid(row=0, column=0, sticky="nsew")
        self.grip = Grip(self, self._bottom_px, self._dragged, self.reset)
        self.grip.grid(row=1, column=0, sticky="ew")
        self.bottom = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent", height=10)
        self.bottom.pack_propagate(False)
        self.bottom.grid(row=2, column=0, sticky="nsew")
        self.bind("<Configure>", lambda _e: self._soon(), add="+")

    # Everything below is in real screen pixels; only what's saved is unscaled.
    def _scale(self):
        return ctk.ScalingTracker.get_widget_scaling(self)

    def _bottom_px(self):
        return self.bottom.winfo_height()

    def _room(self):
        return self.winfo_height() - self.grip.winfo_reqheight()

    def _clamp(self, px):
        s = self._scale()
        most = self._room() - max(self.MIN_TOP * s, self._top_px)
        return int(max(self.MIN_BOTTOM * s, min(px, most)))

    def _wanted(self):
        s = self._scale()
        if self._height is not None:
            return self._height * s
        if self._default is not None:
            return self._default * s
        content = self.top.winfo_reqheight()       # what the scrolling part would like
        return max(self._min_default * s, self._room() - content - 4)

    def _soon(self):
        if self._pending is None:
            self._pending = self.after_idle(self._layout)

    def _layout(self):
        self._pending = None
        if self.winfo_height() > 50:
            px = self._clamp(self._wanted())
            if self.grid_rowconfigure(2)["minsize"] != px:
                self.grid_rowconfigure(2, minsize=px)

    def at_least(self, px):
        """Keep the top this tall (screen pixels) until the bar is dragged; the remembered height stays."""
        self._top_px = px
        self._layout()

    def _dragged(self, px, final):
        self._top_px = 0
        self._height = max(1, round(self._clamp(px) / self._scale()))
        self._layout()
        if final:
            save_height(self._settings, self._key, self._height)

    def reset(self):
        self._height = None
        save_height(self._settings, self._key, None)
        self._layout()


class MessageBox(ctk.CTkFrame):
    """A read-only looking box of messages with its name on top."""

    def __init__(self, parent, title="Messages"):
        super().__init__(parent, fg_color="transparent")
        ctk.CTkLabel(self, text=title, height=20, font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=2)
        self.text = ctk.CTkTextbox(self, height=40, font=ctk.CTkFont(family="Consolas", size=12))
        self.text.pack(fill="both", expand=True)
