"""A single live trace-plot slot, matching the old UI's Live Plot tab.

Each slot shows a real-time scrolling plot of the selected parameters over a
time window. A small control column on the left lets you put each parameter on
the Y1 axis, the Y2 axis, or off, each with its own color. Built on matplotlib
embedded in the customtkinter frame.

This widget is UI-only; it reads from a shared history dict the main window
fills each poll: { name: deque of (timestamp, value) }.
"""

import customtkinter as ctk
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

from .theme import PLOT_COLORS, TREE_BG

_DARK = "#1b1b1b"
_AXES = "#242424"
_GRID = "#3a3a3a"
_TEXT = "#dce4ee"


class _DebouncedCanvas(FigureCanvasTkAgg):
    """Re-render the plot once the window stops changing size.

    matplotlib normally redraws the whole figure on every single resize step,
    which makes dragging / maximizing the window crawl (worst on Windows).
    """

    DELAY_MS = 150

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._pending = None
        self._last_event = None

    def resize(self, event):
        self._last_event = event
        widget = self.get_tk_widget()
        if self._pending is not None:
            widget.after_cancel(self._pending)
        self._pending = widget.after(self.DELAY_MS, self._do_resize)

    def _do_resize(self):
        self._pending = None
        if self._last_event is not None:
            super().resize(self._last_event)


class LivePlotSlot(ctk.CTkFrame):
    def __init__(self, parent, index, history_getter, on_selection_change=None):
        super().__init__(parent, fg_color=TREE_BG, corner_radius=8)
        self.index = index
        self._history = history_getter
        self._on_change = on_selection_change or (lambda: None)
        self.axis_map = {}          # name -> "off" | "Y1" | "Y2"
        self._color_of = {}         # name -> color
        self._window_sec = 30.0
        self._show_selected_only = False

        # Left: parameter selector (scrollable). Right: the plot.
        self._ctrl = ctk.CTkScrollableFrame(self, width=190, label_text=f"Plot {index + 1}")
        self._ctrl.pack(side="left", fill="y", padx=(6, 2), pady=6)

        self._fig = Figure(figsize=(5, 2.2), dpi=100, facecolor=_DARK)
        self._ax = self._fig.add_subplot(111)
        self._ax2 = None
        self._style_axes()
        self._canvas = _DebouncedCanvas(self._fig, master=self)
        self._canvas.get_tk_widget().pack(side="right", fill="both", expand=True, padx=6, pady=6)

        self._rows = {}  # name -> control button

    # -- styling --------------------------------------------------------------
    def _style_axes(self):
        for ax in (self._ax, self._ax2):
            if ax is None:
                continue
            ax.set_facecolor(_AXES)
            ax.tick_params(colors=_TEXT, labelsize=8)
            for spine in ax.spines.values():
                spine.set_color(_GRID)
        self._ax.grid(True, color=_GRID, linewidth=0.5)

    # -- parameter list -------------------------------------------------------
    def sync_parameters(self, enabled_names, saved_axes=None):
        """Rebuild the control list to match the currently enabled parameters."""
        for w in list(self._rows.values()):
            w.destroy()
        self._rows.clear()
        for i, name in enumerate(enabled_names):
            color = PLOT_COLORS[i % len(PLOT_COLORS)]
            self._color_of[name] = color
            if name not in self.axis_map:
                self.axis_map[name] = "off"
        if saved_axes:
            for name, axis in saved_axes.items():
                if name in self.axis_map:
                    self.axis_map[name] = axis
        for name in enabled_names:
            self._add_row(name)
        self.redraw()

    def _add_row(self, name):
        color = self._color_of.get(name, "#888888")
        row = ctk.CTkFrame(self._ctrl, fg_color="transparent")
        row.pack(fill="x", pady=1)
        ctk.CTkLabel(row, text="●", text_color=color, width=14).pack(side="left")
        btn = ctk.CTkButton(row, text=f"{name}", width=120, height=24, anchor="w",
                            fg_color="gray30", hover_color="gray25",
                            command=lambda n=name: self._cycle_axis(n))
        btn.pack(side="left")
        self._rows[name] = row
        self._refresh_row(name, btn)

    def _refresh_row(self, name, btn):
        axis = self.axis_map.get(name, "off")
        suffix = {"off": "", "Y1": "  [Y1]", "Y2": "  [Y2]"}[axis]
        fg = "gray30" if axis == "off" else self._color_of.get(name, "gray30")
        btn.configure(text=f"{name}{suffix}", fg_color=fg)

    def _cycle_axis(self, name):
        order = ["off", "Y1", "Y2"]
        self.axis_map[name] = order[(order.index(self.axis_map.get(name, "off")) + 1) % 3]
        # find the button in the row
        row = self._rows.get(name)
        if row:
            for child in row.winfo_children():
                if isinstance(child, ctk.CTkButton):
                    self._refresh_row(name, child)
        self._on_change()
        self.redraw()

    # -- settings -------------------------------------------------------------
    def set_window_sec(self, sec):
        self._window_sec = sec
        self.redraw()

    def set_show_selected_only(self, value):
        self._show_selected_only = value
        self.redraw()

    # -- drawing --------------------------------------------------------------
    def redraw(self):
        try:
            self._do_redraw()
        except Exception:
            pass  # never let a draw error crash the window

    def _do_redraw(self):
        history = self._history() or {}
        self._ax.clear()
        if self._ax2 is not None:
            self._ax2.clear()

        now = None
        for dq in history.values():
            if dq:
                now = max(now or 0, dq[-1][0])
        if now is None:
            self._style_axes()
            self._canvas.draw_idle()
            return

        t_min = now - self._window_sec
        need_y2 = any(a == "Y2" for a in self.axis_map.values())
        if need_y2 and self._ax2 is None:
            self._ax2 = self._ax.twinx()
        self._style_axes()

        for name, dq in history.items():
            axis = self.axis_map.get(name, "off")
            if axis == "off":
                continue
            pts = [(t, v) for (t, v) in dq if t >= t_min]
            if not pts:
                continue
            xs = [t - now for (t, v) in pts]  # seconds ago (negative..0)
            ys = [v for (t, v) in pts]
            target = self._ax if axis == "Y1" else (self._ax2 or self._ax)
            target.plot(xs, ys, color=self._color_of.get(name, "#888"), linewidth=1.3, label=name)

        self._ax.set_xlim(-self._window_sec, 0)
        handles, labels = self._ax.get_legend_handles_labels()
        if handles:
            leg = self._ax.legend(loc="upper left", fontsize=7, facecolor=_AXES, edgecolor=_GRID)
            for text in leg.get_texts():
                text.set_color(_TEXT)
        self._canvas.draw_idle()
