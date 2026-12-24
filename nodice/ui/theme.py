"""Shared look-and-feel constants, matching the v1.5.0 wrapper UI."""

import customtkinter as ctk

# Light / Dark / System (follows Windows). Chosen in Settings, remembered.
APPEARANCE_CHOICES = ("Light", "Dark", "System")
APPEARANCE = "System"              # default: follow the OS light/dark setting
COLOR_THEME = "blue"

WINDOW_SIZE = "1260x840"
WINDOW_MIN = (980, 660)
SIDEBAR_WIDTH = 176

# Accent colors used on action buttons (same palette as the old UI).
BLUE = "#1f6aa5"
BLUE_HOVER = "#144870"
GREEN = "#1e8449"
GREEN_HOVER = "#17693a"
RED = "#c0392b"
RED_HOVER = "#922b21"
PURPLE = "#8e44ad"
PURPLE_HOVER = "#6c3483"
GREY = ("gray55", "gray40")
MUTED = ("gray38", "gray60")          # explanations, less important text
AMBER = ("#9a6700", "#e5a50a")        # careful
CARD = ("gray93", "gray21")           # a card on a page
OK_TEXT = ("#2e7d32", "#4CAF50")
BAD_TEXT = ("#b3261e", "#ff8a80")
GRIP = ("gray62", "gray42")           # the bars you drag, scrollbars
OFF_BUTTON = ("gray85", "gray24")     # a button for something the picked adapter can't do
# Grey buttons: only a page's main action is coloured.
SECOND = dict(fg_color=("gray78", "gray33"), hover_color=("gray70", "gray40"), text_color=("gray10", "gray90"))



def widget_colors():
    """Our colours for CustomTkinter's own widgets: grey dropdowns, so the blue
    buttons stand out, and choices you can read in light mode too.
    Call after ctk.set_default_color_theme()."""
    ctk.ThemeManager.theme["CTkButton"].update(fg_color=[BLUE, BLUE], hover_color=[BLUE_HOVER, BLUE_HOVER])
    ctk.ThemeManager.theme["CTkSegmentedButton"].update(
        fg_color=["gray45", "gray30"], unselected_color=["gray45", "gray30"],
        unselected_hover_color=["gray38", "gray40"], selected_color=[BLUE, BLUE],
        selected_hover_color=[BLUE_HOVER, BLUE_HOVER])
    ctk.ThemeManager.theme["CTkOptionMenu"].update(
        fg_color=["gray84", "gray28"], button_color=["gray76", "gray36"],
        button_hover_color=["gray68", "gray44"], text_color=["gray10", "gray90"])


# Background of the frames that hold a table or a plot (custom widgets take
# a (light, dark) pair and switch by themselves).
TREE_BG = ("#ffffff", "#2b2b2b")

# Plain Tk / ttk widgets and the plots can't take a (light, dark) pair, so
# they read the colors for the current mode from here and are re-colored
# when the mode changes.
PALETTES = {
    "dark": dict(tree_bg="#2b2b2b", tree_fg="#f2f5f8", head_bg="#1e1e1e", sel="#1f538d",
                 disabled="#6b7178", warn="#f0b429", tx="#4FA3E0", off="gray55",
                 fig="#1b1b1b", axes="#242424", grid="#3a3a3a", text="#dce4ee",
                 canvas="#2b2b2b", tick="gray70", ticktext="gray75",
                 sb_trough="#2b2b2b", sb_thumb="#4a4a4a", sb_thumb_hover="#6a6a6a"),
    "light": dict(tree_bg="#ffffff", tree_fg="#111111", head_bg="#dcdcdc", sel="#3b8ed0",
                  disabled="#a8adb2", warn="#9a6700", tx="#1f6aa5", off="gray45",
                  fig="#ffffff", axes="#fbfbfb", grid="#d4d4d4", text="#1a1a1a",
                  canvas="#dbdbdb", tick="gray40", ticktext="gray25",
                  sb_trough="#ffffff", sb_thumb="#c8c8c8", sb_thumb_hover="#a8a8a8"),
}


# Table font. Consolas looked thin ("written with a pencil"): use the normal
# Windows UI font, falling back on other systems.
TABLE_FONTS = ("Segoe UI", "Liberation Sans", "DejaVu Sans", "Arial")


def table_font(size=10, weight="normal"):
    import tkinter.font as tkfont
    have = set(tkfont.families())
    family = next((f for f in TABLE_FONTS if f in have), "TkDefaultFont")
    return (family, size, weight) if weight != "normal" else (family, size)


def mode():
    """'light' or 'dark': what is on screen now (System already resolved)."""
    return "light" if ctk.get_appearance_mode() == "Light" else "dark"


def pal():
    return PALETTES[mode()]


_listeners = []


def follow(fn):
    """Call `fn` now, and again whenever the screen switches light <-> dark
    (from Settings, or Windows itself when set to System)."""
    _listeners.append(fn)
    fn()


def changed(_mode=None):
    for fn in list(_listeners):
        try:
            fn()
        except Exception:  # noqa: BLE001 - its window was closed: stop calling it
            _listeners.remove(fn)

# Logger parameters table columns (mirrors the old UI).
TREE_COLS = (
    "enabled", "name", "live", "minmax", "unit",
    "address", "source", "match", "size", "bitmask", "signed", "i", "factor", "offset", "comment",
)
TREE_HDRS = (
    "On", "Name", "Live", "Min/Max", "Unit",
    "Used address", "A2L address", "Match", "Size", "Bitmask", "Signed", "I", "Factor", "Offset", "Comment",
)
# The least each column gets; a heading or a value that needs more widens it
# (treeutil.fit_all). Live and Min/Max are sized for numbers still to come.
TREE_WIDTHS = (40, 130, 85, 135, 60, 110, 95, 70, 45, 70, 55, 35, 78, 60, 220)

# Live-plot settings.
MAX_PLOTS = 4
WINDOW_CHOICES = ["15s", "30s", "60s", "120s"]
PLOT_COLORS = [
    "#38bdf8", "#f472b6", "#a3e635", "#fbbf24", "#c084fc", "#fb7185",
    "#2dd4bf", "#fb923c", "#818cf8", "#4ade80", "#e879f9", "#facc15",
]
# The same colors, darker, so they stay readable on a white plot.
_PLOT_LIGHT = dict(zip(PLOT_COLORS, [
    "#0284c7", "#db2777", "#65a30d", "#d97706", "#9333ea", "#e11d48",
    "#0d9488", "#ea580c", "#4f46e5", "#16a34a", "#c026d3", "#ca8a04",
]))


def plot_color(color):
    """A plot color as drawn in the current mode."""
    return _PLOT_LIGHT.get(color, color) if mode() == "light" else color
