"""'Supported adapters' window: the kinds, the ones added by name, and the ones
that were really tested on a car (nodice/adapter_list.py)."""

import os
import subprocess
import sys
from tkinter import ttk

import customtkinter as ctk

from .. import adapter_list
from . import dialogs as messagebox
from . import placement, theme
from .icon import apply_popup_icon
from .widgets import second_button

COLUMNS = (("Connection", 160), ("Tested on a car", 130), ("Logging", 125), ("Reading", 125),
           ("Flashing", 125), ("Body modules", 125))
HEADINGS = {adapter_list.KINDS: "Kinds of adapters",
            adapter_list.BY_NAME: "Added by name",
            adapter_list.CONFIRMED: "Tested and confirmed on a car"}
HINT = ("\"Expected\", \"The test decides\" and \"Not known\" mean that nobody has tried it on a car yet. "
        "Logging includes fault codes, and the body modules include the dash clock. Click an adapter to read more about it.")


class AdaptersDialog(ctk.CTkToplevel):

    def __init__(self, parent):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("Supported adapters")
        self.geometry("1120x700")
        self.transient(parent)
        self._notes = {}

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(side="bottom", fill="x", padx=14, pady=(4, 12))
        second_button(row, "Open as spreadsheet", self._open, width=170).pack(side="left")
        second_button(row, "Close", self.destroy, width=90).pack(side="right")
        self._note = ctk.CTkLabel(self, text=HINT, anchor="nw", justify="left", wraplength=1080, height=56)
        self._note.pack(side="bottom", fill="x", padx=16, pady=(4, 2))

        box = ctk.CTkFrame(self, corner_radius=8)
        box.pack(fill="both", expand=True, padx=14, pady=(12, 0))
        self.table = tree = ttk.Treeview(box, columns=[c for c, _w in COLUMNS], show="tree headings",
                                         selectmode="browse", style="Volvo.Treeview")
        tree.heading("#0", text="Adapter", anchor="w")
        tree.column("#0", width=270, stretch=True)
        for name, width in COLUMNS:
            tree.heading(name, text=name, anchor="w")
            tree.column(name, width=width, anchor="w", stretch=False)
        bar = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y", pady=4)
        tree.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=4)
        tree.tag_configure("list", font=theme.table_font(11, "bold"))
        for name, rows in adapter_list.load().items():
            top = tree.insert("", "end", text=HEADINGS[name], open=True, tags=("list",))
            for r in rows:
                item = tree.insert(top, "end", text=r["Adapter"], values=[r[c] for c, _w in COLUMNS])
                self._notes[item] = r["Notes"]
        tree.bind("<<TreeviewSelect>>", lambda _e: self._pick())
        placement.place(self, parent, "adapters")
        self.after(50, self.lift)

    def _pick(self):
        item = (self.table.selection() or ("",))[0]
        note = self._notes.get(item)
        self._note.configure(text=HINT if note is None else
                             f"{self.table.item(item, 'text')}: {note or 'nothing else to know.'}")

    def _open(self):
        try:
            path = adapter_list.copy_for_user()
            if sys.platform == "win32":
                os.startfile(path)  # noqa: S606 - our own list
            else:
                subprocess.Popen(["xdg-open", path])
        except OSError as exc:
            messagebox.showerror("Supported adapters", f"The spreadsheet can't be opened: {exc}", parent=self)
