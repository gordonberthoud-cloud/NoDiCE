"""Pick EDC17 (VAG TP2.0) RAM channels to add to the Logger.

Unlike the A2L picker, these channels are already ported to the coworker's
C1152 ECU (there is no A2L for it). Each carries a confidence tier -- shown
here so an uncertain address is never mistaken for a proven one:

* confirmed  exact code match in both software versions
* likely     ~80-90% right (a strong single match, or right next to a
             confirmed channel)
* tentative  ~40-60% right -- a lead to confirm on the car, not a fact

Reading these live over TP2.0 is NEVER TESTED. A value that makes no sense
means a wrong address: confirm it on the car and Edit it by hand.
"""

import tkinter as tk
from tkinter import ttk

import customtkinter as ctk

from ..logging_params import clash
from ..platforms import edc17
from .icon import apply_popup_icon
from .treeutil import enable_autosize
from . import placement

COLS = ("logged", "name", "addr", "size", "signed", "factor", "offset", "unit", "conf", "desc")
HDRS = ("In logger", "Name", "C1152 address", "Size", "Signed", "Factor", "Offset", "Unit", "Confidence", "From (C908)")
WIDTHS = (70, 230, 110, 45, 55, 90, 65, 70, 95, 120)

TIER_LABEL = {"confirmed": "confirmed", "likely": "likely", "tentative": "tentative"}


class Edc17Picker(ctk.CTkToplevel):
    """Call .show() -> list of LogParameter to add (may be empty)."""

    def __init__(self, parent, existing=(), platform="VAG"):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title(f"Add EDC17 channels  ({platform})")
        self.geometry("1150x720")
        self._existing = list(existing)
        self.result = []
        self._all = edc17.load_channels()
        self._shown = []
        self._after = None

        note = ("These RAM channels were recovered offline from a reference map pack and ported to this "
                "ECU -- there is no A2L for it, so each address carries a confidence tier (measured by "
                "hiding known channels and re-finding them). Reading them live over TP2.0 is NEVER TESTED; "
                "if a value looks wrong the address is wrong -- confirm it on the car and Edit it.")
        ctk.CTkLabel(self, text=note, wraplength=1100, justify="left",
                     text_color=("gray30", "gray70")).pack(fill="x", padx=14, pady=(12, 4))

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 4))
        ctk.CTkLabel(row, text="Search:").pack(side="left")
        self._q = tk.StringVar()
        entry = ctk.CTkEntry(row, textvariable=self._q, width=320,
                             placeholder_text="name or unit, e.g. Epm_nEng  or  rpm")
        entry.pack(side="left", padx=8)
        self.first_focus = entry         # start typing straight away
        self._q.trace_add("write", lambda *_a: self._schedule_search())
        # confidence filters
        self._show = {t: tk.BooleanVar(value=(t != "tentative")) for t in edc17.CHANNEL_TIERS}
        for t in edc17.CHANNEL_TIERS:
            ctk.CTkCheckBox(row, text=TIER_LABEL[t], variable=self._show[t], width=20,
                            command=self._search).pack(side="left", padx=(10, 0))
        self._count = ctk.CTkLabel(row, text="", text_color=("gray38", "gray60"))
        self._count.pack(side="left", padx=12)

        frame = ctk.CTkFrame(self, corner_radius=8)
        frame.pack(fill="both", expand=True, padx=14, pady=4)
        self.tree = ttk.Treeview(frame, columns=COLS, show="headings", selectmode="extended",
                                 style="Volvo.Treeview")
        for c, h, w in zip(COLS, HDRS, WIDTHS):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=30, stretch=(c == "desc"), anchor="w")
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview,
                            style="Volvo.Vertical.TScrollbar")
        self.tree.grid(row=0, column=0, sticky="nsew"); vsb.grid(row=0, column=1, sticky="ns")
        from .treeutil import autohide
        self.tree.configure(yscrollcommand=autohide(vsb))
        frame.grid_rowconfigure(0, weight=1); frame.grid_columnconfigure(0, weight=1)
        enable_autosize(self.tree)
        self.tree.bind("<Double-Button-1>", lambda _e: self._add())

        act = ctk.CTkFrame(self, fg_color="transparent")
        act.pack(fill="x", padx=14, pady=(2, 12))
        self._add_btn = ctk.CTkButton(act, text="＋  Add selected", width=140, command=self._add)
        self._add_btn.pack(side="left")
        ctk.CTkButton(act, text="Done", width=90, fg_color=("gray52", "gray35"),
                      hover_color=("gray42", "gray25"), command=self._done).pack(side="right")
        self._msg = ctk.CTkLabel(act, text="Select rows (Ctrl/Shift-click for several), then Add.",
                                 text_color=("gray35", "gray65"))
        self._msg.pack(side="left", padx=12)

        if not self._all:
            self._msg.configure(text="The EDC17 channel list isn't bundled with this build.")
            self._add_btn.configure(state="disabled")
        self._search()

    # -- search / display -----------------------------------------------------
    def _schedule_search(self):
        if self._after is not None:
            self.after_cancel(self._after)
        self._after = self.after(200, self._search)

    def _in_logger(self, p):
        for e in self._existing + self.result:
            if e.name == p.name:
                return True
        return False

    def _search(self):
        self._after = None
        self.tree.delete(*self.tree.get_children())
        q = self._q.get().strip().lower()
        tiers = {t for t, v in self._show.items() if v.get()}
        matched = [p for p in self._all
                   if p.match in tiers
                   and (not q or q in p.name.lower() or q in (p.unit or "").lower())]
        self._shown = matched[:500]
        for i, p in enumerate(self._shown):
            self.tree.insert("", "end", iid=str(i), values=(
                "\u2713 yes" if self._in_logger(p) else "",
                p.name, f"0x{p.addr:08X}", p.size, "yes" if p.is_signed else "no",
                f"{p.factor:.7g}", f"{p.offset:.6g}", p.unit, p.match,
                f"0x{p.source_addr:08X}" if p.source_addr is not None else ""))
        self._count.configure(text=f"{len(self._shown)} shown of {len(matched):,}"
                              + (" (first 500, type to narrow)" if len(matched) > 500 else ""))

    # -- add ------------------------------------------------------------------
    def _add(self):
        picks = [self._shown[int(i)] for i in self.tree.selection()]
        if not picks:
            self._msg.configure(text="Select one or more rows first (Ctrl/Shift-click for several).")
            return
        import copy
        added, dupes = [], []
        for p in picks:
            prm = copy.copy(p)
            old = clash(prm, self._existing + self.result + added)
            if old is not None:
                dupes.append(f"{prm.name} (same RAM as {old.name})")
                continue
            added.append(prm)
        self.result += added
        text = f"Added {len(added)} channel(s)."
        if dupes:
            text += (" Already logged, not added again: " + ", ".join(dupes[:6])
                     + ("\u2026" if len(dupes) > 6 else ""))
        self._msg.configure(text=text)
        if added or dupes:
            self._search()

    def _done(self):
        self.destroy()

    def show(self):
        placement.place(self, self.master, "edc17_picker")
        self.grab_set()
        self.wait_window()
        return self.result
