"""'CAN Logs' window: the CAN traffic recorded during each Read and Flash."""

import datetime
import os
from tkinter import ttk

import customtkinter as ctk

from .treeutil import enable_autosize
from ..can import traffic
from ..paths import can_log_dir, open_in_explorer
from .icon import apply_popup_icon
from . import placement

SHOW_LINES = 3000
EMPTY_TEXT = ("No CAN traffic logs yet. Each Read and Flash records every frame it sends and "
              "receives here.")


def _size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024


class CanLogDialog(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("NoDiCE CAN Traffic Logs")
        self.geometry("980x600")
        self.transient(parent)
        self._rows = []

        ctk.CTkLabel(self, text=f"Saved in: {can_log_dir()}", anchor="w",
                     text_color=("gray35", "gray65")).pack(fill="x", padx=14, pady=(12, 4))
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=4)

        left = ctk.CTkFrame(body, corner_radius=8)
        left.pack(side="left", fill="y")
        self._list = ttk.Treeview(left, columns=("when", "kind", "size"), show="headings",
                                  selectmode="browse", height=18, style="Volvo.Treeview")
        for c, h, w in (("when", "When", 140), ("kind", "Job", 60), ("size", "Size", 75)):
            self._list.heading(c, text=h)
            self._list.column(c, width=w, anchor="w", stretch=False)
        self._list.pack(fill="y", expand=True, padx=4, pady=4)
        self._list.bind("<<TreeviewSelect>>", lambda _e: self._show())
        enable_autosize(self._list)

        right = ctk.CTkFrame(body, fg_color="transparent")
        right.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self._note = ctk.CTkLabel(right, text="", anchor="w", text_color=("gray35", "gray65"))
        self._note.pack(fill="x")
        self._box = ctk.CTkTextbox(right, font=ctk.CTkFont(family="Consolas", size=12), wrap="none")
        self._box.pack(fill="both", expand=True)

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkButton(row, text="\U0001f4c4  Open file", width=120, command=self._open_file).pack(side="left", padx=(0, 6))
        ctk.CTkButton(row, text="\U0001f4c2  Open log folder", width=150,
                      command=self._open_folder).pack(side="left", padx=6)
        ctk.CTkButton(row, text="↻  Refresh", width=100, command=self._load).pack(side="left", padx=6)
        ctk.CTkButton(row, text="Close", width=90, fg_color=("gray55", "gray40"), command=self.destroy).pack(side="right")
        self._load()
        placement.place(self, parent, "can_logs")
        self.after(50, self.lift)

    def _selected(self):
        sel = self._list.selection()
        return self._rows[int(sel[0])][0] if sel else None

    def _load(self):
        self._rows = traffic.list_logs()
        self._list.delete(*self._list.get_children())
        for i, (path, size, mtime) in enumerate(self._rows):
            kind = os.path.basename(path).split("_", 1)[0]
            when = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
            self._list.insert("", "end", iid=str(i), values=(when, kind, _size(size)))
        if self._rows:
            self._list.selection_set("0")
        else:
            self._set_text(EMPTY_TEXT)
            self._note.configure(text="")

    def _set_text(self, text):
        self._box.configure(state="normal")
        self._box.delete("1.0", "end")
        self._box.insert("1.0", text)
        self._box.configure(state="disabled")

    def _show(self):
        path = self._selected()
        if not path:
            return
        try:
            lines, cut = traffic.tail(path, SHOW_LINES)
        except OSError as exc:
            self._set_text(f"Couldn't read {path}: {exc}")
            return
        self._note.configure(text=os.path.basename(path) + (
            f"   (showing the last {len(lines):,} lines, where a failure shows up; "
            "Open file for all of it)" if cut else ""))
        self._set_text("\n".join(lines))
        self._box.see("end")

    def _open_file(self):
        path = self._selected()
        if path:
            open_file(path)

    def _open_folder(self):
        path = self._selected()
        open_in_explorer(path or can_log_dir())


def open_file(path):
    """Open a file in its default program (Notepad for .log on Windows)."""
    import subprocess
    import sys
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 -- user's own file
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
