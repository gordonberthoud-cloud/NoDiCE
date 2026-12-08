"""'Connect NoDiCE to GitHub' -- paste a read-only key once so updates work.

NoDiCE's GitHub project is private, so the packaged exe needs a GitHub key
(a fine-grained, read-only personal access token limited to the NoDiCE repo)
to download new versions. This dialog explains it in plain steps, opens the
right GitHub page, and hands the pasted key back to be saved.
"""

import webbrowser

import customtkinter as ctk

from .icon import apply_popup_icon
from . import placement

NEW_KEY_URL = "https://github.com/settings/personal-access-tokens/new"

STEPS = (
    "1.  Click \"Open GitHub\" below (sign in if asked).\n"
    "2.  Token name: NoDiCE updates.   Expiration: pick the longest option.\n"
    "3.  Repository access: choose \"Only select repositories\", then pick NoDiCE.\n"
    "4.  Permissions: find \"Contents\" and set it to \"Read-only\".\n"
    "5.  Click \"Generate token\", then copy the key (it starts with github_pat_).\n"
    "6.  Paste it below and click Save."
)


class GitHubKeyDialog(ctk.CTkToplevel):
    """Call .show() -> the pasted key (str) or None if cancelled."""

    def __init__(self, parent, reason=""):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("Connect NoDiCE to GitHub")
        self.geometry("620x470")
        self.resizable(False, False)
        self.result = None

        ctk.CTkLabel(self, text="One-time setup for Check for Updates",
                     font=ctk.CTkFont(size=17, weight="bold")).pack(anchor="w", padx=20, pady=(18, 4))
        intro = (reason + "\n\n" if reason else "") + (
            "NoDiCE's GitHub project is private, so it needs a GitHub key to "
            "download updates. The key below is read-only and limited to "
            "NoDiCE, and it's saved only on this computer.")
        ctk.CTkLabel(self, text=intro, wraplength=575, justify="left",
                     text_color=("gray25", "gray75")).pack(anchor="w", padx=20)

        ctk.CTkLabel(self, text=STEPS, justify="left", anchor="w",
                     font=ctk.CTkFont(size=13)).pack(anchor="w", padx=20, pady=(12, 8))
        ctk.CTkButton(self, text="\U0001f310  Open GitHub to create a key", width=260,
                      command=lambda: webbrowser.open(NEW_KEY_URL)).pack(anchor="w", padx=20, pady=(0, 12))

        self._entry = ctk.CTkEntry(self, width=575, show="•",
                                   placeholder_text="Paste your key here (github_pat_...)")
        self._entry.pack(padx=20)
        self._msg = ctk.CTkLabel(self, text="", text_color=("#c0392b", "#e06c75"))
        self._msg.pack(anchor="w", padx=20, pady=(4, 0))

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack(pady=12)
        ctk.CTkButton(btns, text="Save and check again", width=170, command=self._save).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Cancel", width=90, fg_color=("gray55", "gray40"),
                      command=self.destroy).pack(side="left", padx=6)
        self._entry.bind("<Return>", lambda _e: self._save())

    def _save(self):
        key = self._entry.get().strip()
        if not key:
            self._msg.configure(text="Paste the key first.")
            return
        if " " in key or len(key) < 20:
            self._msg.configure(text="That doesn't look like a whole key -- copy it again from GitHub.")
            return
        self.result = key
        self.destroy()

    def show(self):
        placement.place(self, self.master, "github_key")
        self.grab_set()
        self._entry.focus_set()
        self.wait_window()
        return self.result
