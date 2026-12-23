"""A small hover tooltip for any widget. Without a text it stays away."""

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
        if not self.text:
            return
        self._tip = tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tk.Label(tip, text=self.text, background="#333333", foreground="#ffffff", justify="left",
                 wraplength=int(tip.winfo_fpixels("4i")), padx=8, pady=4, font=("Segoe UI", 9)).pack()
        x = self.widget.winfo_rootx() + 10            # over it, or under it where there's no room
        y = self.widget.winfo_rooty() - tip.winfo_reqheight() - 6
        if y < tip.winfo_vrooty():
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        x = max(0, min(x, tip.winfo_vrootx() + tip.winfo_vrootwidth() - tip.winfo_reqwidth()))
        tip.wm_geometry(f"+{x}+{y}")

    def _hide(self, _e=None):
        if self._after is not None:
            self.widget.after_cancel(self._after)
            self._after = None
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None
