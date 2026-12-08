"""The warning shown when Flash is clicked (can be turned off, and back on in Settings)."""

import customtkinter as ctk

from . import theme
from .icon import apply_popup_icon
from . import placement

MESSAGE = ("Flashing failures can happen. It is recommended to have a recovery method "
           "and in the very least a backup read before flashing.")

GO_TO_READ = "read"
PROCEED = "proceed"


class FlashWarningDialog(ctk.CTkToplevel):
    """Call .show() -> (choice, dont_show_again). choice is GO_TO_READ,
    PROCEED, or None if the window was closed (treated as cancel)."""

    def __init__(self, parent):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("Before you flash")
        self.resizable(False, False)
        self.choice = None
        self.dont_show = ctk.BooleanVar(value=False)

        ctk.CTkLabel(self, text="⚠  Before you flash",
                     font=ctk.CTkFont(size=17, weight="bold")).pack(anchor="w", padx=20, pady=(18, 6))
        ctk.CTkLabel(self, text=MESSAGE, wraplength=440, justify="left",
                     font=ctk.CTkFont(size=14)).pack(anchor="w", padx=20)
        ctk.CTkCheckBox(self, text="Don't show again", variable=self.dont_show).pack(anchor="w", padx=20, pady=(14, 0))

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=16)
        ctk.CTkButton(btns, text="Go to Read", width=150,
                      command=lambda: self._pick(GO_TO_READ)).pack(side="left")
        ctk.CTkButton(btns, text="Acknowledge and Proceed", width=200,
                      fg_color=theme.RED, hover_color=theme.RED_HOVER,
                      command=lambda: self._pick(PROCEED)).pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _pick(self, choice):
        self.choice = choice
        self.destroy()

    def show(self):
        placement.place(self, self.master, "flash_warning")
        self.grab_set()
        self.wait_window()
        return self.choice, bool(self.dont_show.get())
