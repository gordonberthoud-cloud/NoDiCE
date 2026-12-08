"""'Error Log' window: read the error log in-app, open its folder, copy, clear."""

import os

import customtkinter as ctk

from . import dialogs as messagebox
from ..paths import open_in_explorer
from .icon import apply_popup_icon
from . import placement

EMPTY_TEXT = "No errors logged yet. When something fails, the details are saved here."


class ErrorLogDialog(ctk.CTkToplevel):
    def __init__(self, parent, log_path, folder):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("NoDiCE Error Log")
        self.geometry("820x520")
        self.transient(parent)
        self._path, self._folder = log_path, folder

        ctk.CTkLabel(self, text=f"Saved at: {log_path}", anchor="w",
                     text_color=("gray35", "gray65")).pack(fill="x", padx=14, pady=(12, 4))
        self._box = ctk.CTkTextbox(self, font=ctk.CTkFont(family="Consolas", size=12), wrap="none")
        self._box.pack(fill="both", expand=True, padx=14, pady=4)

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkButton(row, text="\U0001f4c2  Open log folder", width=150,
                      command=lambda: open_in_explorer(self._path if os.path.exists(self._path) else self._folder)
                      ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(row, text="\U0001f4cb  Copy all", width=110, command=self._copy).pack(side="left", padx=6)
        ctk.CTkButton(row, text="↻  Refresh", width=100, command=self._load).pack(side="left", padx=6)
        ctk.CTkButton(row, text="\U0001f5d1  Clear log", width=110, fg_color="#a33", hover_color="#c44",
                      command=self._clear).pack(side="left", padx=6)
        ctk.CTkButton(row, text="Close", width=90, fg_color=("gray55", "gray40"),
                      command=self.destroy).pack(side="right")
        self._load()
        placement.place(self, parent, "error_log")
        self.after(50, self.lift)

    def _read(self):
        try:
            with open(self._path, encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def _load(self):
        text = self._read()
        self._box.configure(state="normal")
        self._box.delete("1.0", "end")
        self._box.insert("1.0", text or EMPTY_TEXT)
        self._box.configure(state="disabled")
        self._box.see("end")

    def _copy(self):
        self.clipboard_clear()
        self.clipboard_append(self._read())

    def _clear(self):
        if not os.path.exists(self._path):
            return
        if messagebox.askyesno("Clear error log", parent=self,
                               message="Delete everything in the error log?"):
            open(self._path, "w").close()
            self._load()
