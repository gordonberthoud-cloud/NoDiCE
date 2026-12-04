"""Shared look-and-feel constants, matching the v1.5.0 wrapper UI."""

APPEARANCE = "dark"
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
GREY = "gray40"

# Dark Treeview palette.
TREE_BG = "#2b2b2b"
TREE_FG = "#dce4ee"
TREE_HEAD_BG = "#1e1e1e"
TREE_SEL = "#1f538d"
TREE_DISABLED_FG = "#7a8288"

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
