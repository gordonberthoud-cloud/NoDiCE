"""Shared look-and-feel constants, matching the v1.5.0 wrapper UI."""

import customtkinter as ctk

# Light / Dark / System (follows Windows). Chosen in Settings, remembered.
APPEARANCE_CHOICES = ("Light", "Dark", "System")
APPEARANCE = "System"              # default: follow the OS light/dark setting
COLOR_THEME = "blue"

WINDOW_SIZE = "1260x840"
WINDOW_MIN = (980, 660)
SIDEBAR_WIDTH = 150

# Accent colors used on action buttons (same palette as the old UI).
BLUE = "#1f6aa5"
BLUE_HOVER = "#144870"
GREEN = "#27ae60"
GREEN_HOVER = "#1e8449"
RED = "#c0392b"
RED_HOVER = "#922b21"
PURPLE = "#8e44ad"
PURPLE_HOVER = "#6c3483"
GREY = ("gray55", "gray40")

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
