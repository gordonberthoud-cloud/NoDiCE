"""A single live trace-plot slot, matching the old UI's Live Plot tab.

Each slot shows a real-time scrolling plot of the selected parameters over a
time window. A small control column on the left lets you put each parameter on
the Y1 axis, the Y2 axis, or off. Only plotted parameters get a color, and
they show their live value beside the name. Built on matplotlib
embedded in the customtkinter frame.

This widget is UI-only; it reads from a shared history dict the main window
fills each poll: { name: deque of (timestamp, value) }.
"""

from tkinter import ttk

import customtkinter as ctk
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

from . import placement, theme
from .theme import PLOT_COLORS, TREE_BG
from .treeutil import fit_column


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
        self._color_of = {}         # name -> color, only while plotted
        self._window_sec = 30.0
        self._show_selected_only = False
        self._lines = {}            # name -> (axis, Line2D) currently drawn
        self._val_text = {}         # name -> value text shown

        # Left: parameter selector. A plain Treeview: one native widget, so
        # switching tabs and scrolling stay quick even with 100+ parameters
        # (a custom-drawn button per row made both slow, worst on Windows).
        side = ctk.CTkFrame(self, fg_color="transparent", width=250)
        side.pack(side="left", fill="y", padx=(6, 2), pady=6)
        ctk.CTkLabel(side, text=f"Plot {index + 1}", font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=4)
        box = ctk.CTkFrame(side, fg_color="transparent")
        box.pack(fill="both", expand=True)
        self._list = ttk.Treeview(box, columns=("name", "axis", "value"), show="headings",
                                  selectmode="none", style="Volvo.Treeview")
        for col, hdr, w, anchor in (("name", "Parameter", 130, "w"), ("axis", "Axis", 38, "center"),
                                    ("value", "Value", 70, "e")):
            self._list.heading(col, text=hdr)
            self._list.column(col, width=w, minwidth=30, stretch=(col == "name"), anchor=anchor)
        fit_column(self._list, "axis", least=38)       # its heading was cut off
        sb = ttk.Scrollbar(box, orient="vertical", command=self._list.yview,
                           style="Volvo.Vertical.TScrollbar")
        self._list.configure(yscrollcommand=sb.set)
        self._list.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self._list.tag_configure("off", foreground=theme.pal()["off"])
        self._list.bind("<ButtonRelease-1>", self._on_list_click)

        self._fig = Figure(figsize=(5, 2.2), dpi=100, facecolor=theme.pal()["fig"])
        self._ax = self._fig.add_subplot(111)
        self._ax2 = self._ax.twinx()          # every plot has a right-hand Y2 axis
        self._ylim = {"Y1": None, "Y2": None}  # None = automatic range
        self._legend = None
        self._style_axes()
        self._ax2.yaxis.tick_right()
        self._ax.set_xlim(-self._window_sec, 0)
        self._plot_canvas = _DebouncedCanvas(self._fig, master=self)
        self._plot_canvas.get_tk_widget().pack(side="right", fill="both", expand=True, padx=6, pady=6)
        self._plot_canvas.mpl_connect("button_press_event", self._on_click)
        self._stale = False
        self._plot_canvas.get_tk_widget().bind("<Map>", self._on_map, add="+")
        theme._listeners.append(self.apply_theme)    # light / dark switch

    def apply_theme(self):
        """Re-color the list and the plot for the current light / dark mode."""
        if not self.winfo_exists():
            raise RuntimeError("closed")
        self._list.tag_configure("off", foreground=theme.pal()["off"])
        for name in self._list.get_children():
            self._refresh_row(name)
        self._fig.set_facecolor(theme.pal()["fig"])
        for _axis, line in self._lines.values():
            line.remove()
        self._lines.clear()                  # rebuilt below in the new colors
        self._style_axes()
        self.redraw()

    # -- styling --------------------------------------------------------------
    def _style_axes(self):
        p = theme.pal()
        for ax in (self._ax, self._ax2):
            ax.set_facecolor(p["axes"])
            ax.tick_params(colors=p["text"], labelsize=8)
            for spine in ax.spines.values():
                spine.set_color(p["grid"])
        self._ax.grid(True, color=p["grid"], linewidth=0.5)
        self._ax2.patch.set_visible(False)     # don't hide Y1's lines and grid

    # -- parameter list -------------------------------------------------------
    @property
    def _rows(self):
        return set(self._list.get_children())

    def sync_parameters(self, enabled_names, saved_axes=None, visible=None, only_plotted=False):
        """Rebuild the control list to match the currently enabled parameters.
        `visible`: names matching the search (None = all); `only_plotted`
        hides the ones that are off."""
        for name in enabled_names:
            if name not in self.axis_map:
                self.axis_map[name] = "off"
        if saved_axes:
            for name, axis in saved_axes.items():
                if name in self.axis_map:
                    self.axis_map[name] = axis
        # Forget parameters that are gone, and colors of ones that are off.
        for name in list(self.axis_map):
            if name not in enabled_names:
                del self.axis_map[name]
        for name in list(self._color_of):
            if self.axis_map.get(name, "off") == "off":
                del self._color_of[name]
        for name in enabled_names:
            if self.axis_map[name] != "off":
                self._give_color(name)
        wanted = [n for n in dict.fromkeys(enabled_names)        # a name listed twice shows once
                  if (visible is None or n in visible)
                  and not (only_plotted and self.axis_map.get(n, "off") == "off")]
        if list(self._list.get_children()) != wanted:
            self._list.delete(*self._list.get_children())
            self._val_text.clear()
            for name in wanted:
                self._list.insert("", "end", iid=name, values=(name, "", ""))
        for name in wanted:
            self._refresh_row(name)
        self.redraw()

    def _give_color(self, name):
        """Only plotted parameters get a color: the first one no other plotted
        parameter in this slot uses."""
        if name in self._color_of:
            return
        used = set(self._color_of.values())
        free = [c for c in PLOT_COLORS if c not in used]
        self._color_of[name] = free[0] if free else PLOT_COLORS[len(used) % len(PLOT_COLORS)]

    def _refresh_row(self, name):
        if not self._list.exists(name):
            return
        axis = self.axis_map.get(name, "off")
        if axis == "off":
            self._list.item(name, values=(name, "", ""), tags=("off",))
            self._val_text.pop(name, None)
        else:
            color = theme.plot_color(self._color_of.get(name, "#888888"))
            self._list.tag_configure(color, foreground=color)
            self._list.item(name, values=(f"● {name}", axis, self._val_text.get(name, "")), tags=(color,))

    def _on_list_click(self, event):
        if self._list.identify_region(event.x, event.y) != "cell":
            return
        name = self._list.identify_row(event.y)
        if name:
            self._cycle_axis(name)

    def _cycle_axis(self, name):
        order = ["off", "Y1", "Y2"]
        new = order[(order.index(self.axis_map.get(name, "off")) + 1) % 3]
        self.axis_map[name] = new
        if new == "off":
            self._color_of.pop(name, None)
        else:
            self._give_color(name)
        self._refresh_row(name)
        self._on_change()
        self.redraw()

    def update_values(self, live):
        """Show the latest value beside each plotted parameter."""
        for name in self._list.get_children():
            if self.axis_map.get(name, "off") == "off":
                continue
            v = live.get(name)
            text = "" if v is None else (f"{v:.6g}" if isinstance(v, float) else str(v))
            if self._val_text.get(name) != text:
                self._val_text[name] = text
                self._list.set(name, "value", text)

    # -- axis range ------------------------------------------------------------
    def _on_click(self, event):
        """Double-click on (or just beside) the left / right axis to set its range."""
        if not getattr(event, "dblclick", False):
            return
        box = self._ax.get_window_extent()
        margin = 45
        if box.x0 - margin * 1.5 < event.x < box.x0 + margin * 0.4:
            which = "Y1"
        elif box.x1 - margin * 0.4 < event.x < box.x1 + margin * 1.5:
            which = "Y2"
        else:
            return
        ax = self._ax if which == "Y1" else self._ax2
        cur = self._ylim[which] or ax.get_ylim()
        AxisRangeDialog(self, f"Plot {self.index + 1}: {which} range", cur, self._ylim[which] is None,
                        lambda rng, w=which: self._set_range(w, rng))

    def _set_range(self, which, rng):
        self._ylim[which] = rng
        self.redraw()

    # -- save / restore (in a preset) --------------------------------
    def get_config(self):
        """The plot's saved state: which parameters are on which axis, and any
        manual Y1/Y2 ranges. Off parameters are left out."""
        return {
            "axes": {n: a for n, a in self.axis_map.items() if a != "off"},
            "ylim": {k: (list(v) if v else None) for k, v in self._ylim.items()},
        }

    def apply_config(self, cfg):
        """Restore a saved get_config(). Call before sync_parameters so the
        axis choices survive the list rebuild (sync keeps them for parameters
        that are still enabled)."""
        cfg = cfg or {}
        self.axis_map.clear()            # nothing left over from the last preset
        self._color_of.clear()
        for name, axis in (cfg.get("axes") or {}).items():
            if axis in ("Y1", "Y2"):
                self.axis_map[name] = axis
                self._give_color(name)
        yl = cfg.get("ylim") or {}
        for k in ("Y1", "Y2"):
            v = yl.get(k)
            self._ylim[k] = tuple(v) if v else None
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
        """Update the lines in place (set_data) rather than clearing and
        rebuilding the axes each time, which is what made the plot tab heavy."""
        history = self._history() or {}
        plotted = {n: a for n, a in self.axis_map.items() if a != "off"}
        # Drop lines that are no longer plotted (or moved to the other axis).
        changed = False
        for name in list(self._lines):
            axis, line = self._lines[name]
            if plotted.get(name) != axis or line.get_color() != theme.plot_color(self._color_of.get(name, "#888")):
                line.remove()
                del self._lines[name]
                changed = True
        now = None
        for name in plotted:
            dq = history.get(name)
            if dq:
                now = max(now or 0, dq[-1][0])
        for name, axis in plotted.items():
            dq = history.get(name)
            if now is None or not dq:
                xs, ys = [], []
            else:
                t_min = now - self._window_sec
                pts = [(t - now, v) for (t, v) in dq if t >= t_min]
                xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
            if name not in self._lines:
                target = self._ax if axis == "Y1" else self._ax2
                (line,) = target.plot(xs, ys, color=theme.plot_color(self._color_of.get(name, "#888")), linewidth=1.3,
                                      label=name)
                self._lines[name] = (axis, line)
                changed = True
            else:
                self._lines[name][1].set_data(xs, ys)

        self._ax.set_xlim(-self._window_sec, 0)
        for which, ax in (("Y1", self._ax), ("Y2", self._ax2)):
            if self._ylim[which]:
                ax.set_ylim(*self._ylim[which])
            else:
                has = any(a == which and len(l.get_xdata()) for a, l in self._lines.values())
                ax.relim(visible_only=True)
                if has:
                    ax.set_autoscaley_on(True)       # a fixed range turned it off
                    ax.autoscale_view(scalex=False, scaley=True)
                else:
                    ax.set_ylim(0, 1)
        if changed:
            if self._legend is not None:
                self._legend.remove()
                self._legend = None
            h1, l1 = self._ax.get_legend_handles_labels()
            h2, l2 = self._ax2.get_legend_handles_labels()
            handles, labels = h1 + h2, l1 + [f"{x} (Y2)" for x in l2]
            if handles:
                # On the Y2 axes so it is drawn above both sets of lines.
                self._legend = self._ax2.legend(handles, labels, loc="upper left", fontsize=7,
                                                facecolor=theme.pal()["axes"], edgecolor=theme.pal()["grid"])
                for text in self._legend.get_texts():
                    text.set_color(theme.pal()["text"])
        if self.winfo_ismapped():
            self._plot_canvas.draw_idle()
        else:
            self._stale = True            # drawn when it comes on screen (see _on_map)

    def _on_map(self, _event=None):
        if self._stale:
            self._stale = False
            self._plot_canvas.draw_idle()


class AxisRangeDialog(ctk.CTkToplevel):
    """Min / max for one axis, with Auto (let the data decide), OK and Cancel."""

    def __init__(self, parent, title, current, is_auto, on_done):
        super().__init__(parent)
        try:
            from .icon import apply_popup_icon
            apply_popup_icon(self)
        except Exception:  # noqa: BLE001
            pass
        self.title(title)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self._done = on_done
        lo, hi = current
        ctk.CTkLabel(self, text=title, font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(14, 2))
        ctk.CTkLabel(self, text="Automatic now" if is_auto else "Fixed range now",
                     text_color=("gray38", "gray60")).grid(row=1, column=0, columnspan=2, sticky="w", padx=16)
        self._min = ctk.CTkEntry(self, width=140)
        self._max = ctk.CTkEntry(self, width=140)
        for r, (lbl, e, v) in enumerate((("Max:", self._max, hi), ("Min:", self._min, lo)), start=2):
            ctk.CTkLabel(self, text=lbl, width=50, anchor="w").grid(row=r, column=0, sticky="w", padx=(16, 4), pady=4)
            e.insert(0, f"{v:.6g}")
            e.grid(row=r, column=1, sticky="w", padx=(0, 16), pady=4)
        self._msg = ctk.CTkLabel(self, text="", text_color=("#9a6700", "#e5a50a"))
        self._msg.grid(row=4, column=0, columnspan=2, sticky="w", padx=16)
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.grid(row=5, column=0, columnspan=2, sticky="ew", padx=16, pady=(4, 14))
        ctk.CTkButton(row, text="Auto", width=70, fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                      command=self._auto).pack(side="left")
        ctk.CTkButton(row, text="OK", width=70, command=self._ok).pack(side="left", padx=6)
        ctk.CTkButton(row, text="Cancel", width=70, fg_color=("gray55", "gray40"), command=self.destroy).pack(side="left")
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        placement.place(self, parent, "axis_range")
        self.after(50, lambda: (self.lift(), self._max.focus_set()))

    def _auto(self):
        self._done(None)
        self.destroy()

    def _ok(self):
        try:
            lo, hi = float(self._min.get()), float(self._max.get())
        except ValueError:
            self._msg.configure(text="Type numbers, e.g. 0 and 7000.")
            return
        if lo >= hi:
            self._msg.configure(text="Max must be bigger than min.")
            return
        self._done((lo, hi))
        self.destroy()
