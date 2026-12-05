"""A small hover tooltip for any widget."""

import tkinter as tk


class Tooltip:
    DELAY_MS = 500

    def __init__(self, widget, text):
        self.widget, self.text = widget, text
        self._after = self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _e=None):
        self._hide()
        self._after = self.widget.after(self.DELAY_MS, self._show)

    def _show(self):
        self._after = None
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() - 30
        self._tip = tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        tk.Label(tip, text=self.text, background="#333333", foreground="#ffffff",
                 padx=8, pady=4, font=("Segoe UI", 9)).pack()

    def _hide(self, _e=None):
        if self._after is not None:
            self.widget.after_cancel(self._after)
            self._after = None
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None
