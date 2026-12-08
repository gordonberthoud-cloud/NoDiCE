"""Convert page: a unit converter and a calculator (Gordon, 2026-12-08)."""

import tkinter as tk

import customtkinter as ctk

from .. import units
from ..calc import CalcError, evaluate, fmt

_NOTES = {
    "Lambda / AFR": f"AFR is for petrol: lambda 1 = {units.STOICH_PETROL} AFR.",
    "Injector flow": "lb/h uses the usual petrol rule: cc/min ÷ 10.5.",
    "Pressure": "Gauge or absolute isn't changed: 1013 hPa absolute is 14.7 psi absolute.",
}

_TIPS = ("Examples:   12.9 * 6520 / 1200   (injector duty % from ms and rpm)\n"
         "                 2^10      sqrt(2)      ans * 1.8 + 32      round(ans, 2)\n"
         "Press Enter to work it out. ans is the last answer; click a line below to reuse it.")


class ConvertPage(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, corner_radius=12)
        self.app = app
        self._ans = 0.0

        ctk.CTkLabel(self, text="Convert", font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(self, text="Change units and do quick sums. To show a Logger value in another unit, "
                                "right-click it on the Logger (or use Units ▾ there).",
                     text_color=("gray38", "gray60"), wraplength=900, justify="left").pack(anchor="w", padx=18)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=10)
        body.grid_columnconfigure((0, 1), weight=1, uniform="half")
        body.grid_rowconfigure(0, weight=1)
        self._build_converter(body).grid(row=0, column=0, sticky="nsew", padx=6)
        self._build_calculator(body).grid(row=0, column=1, sticky="nsew", padx=6)

    # -- unit converter ---------------------------------------------------------
    def _build_converter(self, parent):
        card = ctk.CTkFrame(parent, corner_radius=10)
        ctk.CTkLabel(card, text="Units", font=ctk.CTkFont(size=16, weight="bold")).pack(anchor="w", padx=14, pady=(12, 6))

        row = ctk.CTkFrame(card, fg_color="transparent"); row.pack(fill="x", padx=14)
        ctk.CTkLabel(row, text="What:", width=60, anchor="w").pack(side="left")
        self._group = tk.StringVar(value="Time")
        ctk.CTkOptionMenu(row, variable=self._group, values=list(units.GROUPS),
                          width=200, command=lambda _v: self._group_changed()).pack(side="left")

        row = ctk.CTkFrame(card, fg_color="transparent"); row.pack(fill="x", padx=14, pady=(8, 0))
        ctk.CTkLabel(row, text="Value:", width=60, anchor="w").pack(side="left")
        self._value = tk.StringVar(value="1")
        ent = ctk.CTkEntry(row, textvariable=self._value, width=140)
        ent.pack(side="left")
        self._from = tk.StringVar()
        self._from_menu = ctk.CTkOptionMenu(row, variable=self._from, values=["-"], width=110,
                                            command=lambda _v: self._update_table())
        self._from_menu.pack(side="left", padx=(6, 0))
        self._value.trace_add("write", lambda *_: self._update_table())

        self._note = ctk.CTkLabel(card, text="", text_color=("gray38", "gray60"), wraplength=380, justify="left")
        self._note.pack(anchor="w", padx=14, pady=(6, 0))
        self._table = ctk.CTkFrame(card, fg_color="transparent")
        self._table.pack(fill="both", expand=True, padx=14, pady=(6, 12))
        self._group_changed()
        return card

    def _group_changed(self):
        names = [u for u, _a, _b in units.GROUPS[self._group.get()]]
        self._from_menu.configure(values=names)
        self._from.set(names[0])
        self._note.configure(text=_NOTES.get(self._group.get(), ""))
        self._update_table()

    def _update_table(self):
        for w in self._table.winfo_children():
            w.destroy()
        group, frm = self._group.get(), self._from.get()
        try:
            value = evaluate(self._value.get(), self._ans)
        except CalcError as exc:
            ctk.CTkLabel(self._table, text=str(exc), text_color=("#c0392b", "#e06c75"),
                         wraplength=380, justify="left").pack(anchor="w")
            return
        for i, (u, _a, _b) in enumerate(units.GROUPS[group]):
            out = units.convert_in(group, value, frm, u)
            text = fmt(out)
            line = ctk.CTkFrame(self._table, fg_color=("gray86", "gray20") if u == frm else "transparent",
                                corner_radius=6)
            line.pack(fill="x", pady=1)
            ctk.CTkLabel(line, text=text, anchor="e", width=170,
                         font=ctk.CTkFont(size=15, weight="bold" if u == frm else "normal")).pack(side="left", padx=(6, 8))
            ctk.CTkLabel(line, text=u, anchor="w", width=70).pack(side="left")
            ctk.CTkButton(line, text="Copy", width=52, height=24, fg_color=("gray60", "gray35"),
                          hover_color=("gray50", "gray45"),
                          command=lambda t=text: self._copy(t)).pack(side="right", padx=4)

    # -- calculator -----------------------------------------------------------------
    def _build_calculator(self, parent):
        card = ctk.CTkFrame(parent, corner_radius=10)
        ctk.CTkLabel(card, text="Calculator", font=ctk.CTkFont(size=16, weight="bold")).pack(anchor="w", padx=14, pady=(12, 6))
        self._expr = tk.StringVar()
        ent = ctk.CTkEntry(card, textvariable=self._expr, height=34, font=ctk.CTkFont(size=15),
                           placeholder_text="Type a sum, e.g. 12.9 * 6520 / 1200")
        ent.pack(fill="x", padx=14)
        ent.bind("<Return>", lambda _e: self._calc())
        ent.bind("<KP_Enter>", lambda _e: self._calc())
        self._entry = ent

        row = ctk.CTkFrame(card, fg_color="transparent"); row.pack(fill="x", padx=14, pady=(8, 0))
        self._result = ctk.CTkLabel(row, text="= ", anchor="w", font=ctk.CTkFont(size=22, weight="bold"))
        self._result.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(row, text="Copy", width=60, command=lambda: self._copy(fmt(self._ans))).pack(side="right")
        ctk.CTkButton(row, text="=", width=44, command=self._calc).pack(side="right", padx=6)

        ctk.CTkLabel(card, text=_TIPS, text_color=("gray38", "gray60"), justify="left",
                     anchor="w").pack(anchor="w", padx=14, pady=(6, 4))
        self._history = tk.Listbox(card, height=10, activestyle="none", borderwidth=0, highlightthickness=0,
                                   font=("Consolas", 11))
        self._history.pack(fill="both", expand=True, padx=14, pady=(2, 12))
        self._history.bind("<<ListboxSelect>>", self._reuse)
        self._style_history()
        return card

    def _style_history(self):
        dark = ctk.get_appearance_mode() == "Dark"
        self._history.configure(bg="#2b2b2b" if dark else "#f2f2f2", fg="#e6e6e6" if dark else "#1a1a1a",
                                selectbackground="#1f6aa5", selectforeground="white")

    def _calc(self):
        text = self._expr.get()
        try:
            out = evaluate(text, self._ans)
        except CalcError as exc:
            self._result.configure(text=str(exc), text_color=("#c0392b", "#e06c75"),
                                   font=ctk.CTkFont(size=14))
            return
        self._ans = out
        self._result.configure(text=f"= {fmt(out)}", text_color=("gray10", "gray90"),
                               font=ctk.CTkFont(size=22, weight="bold"))
        self._history.insert(0, f"{text.strip()}  =  {fmt(out)}")
        self._style_history()

    def _reuse(self, _event=None):
        sel = self._history.curselection()
        if not sel:
            return
        expr = self._history.get(sel[0]).rsplit("  =  ", 1)[0]
        self._expr.set(expr)
        self._entry.icursor("end")
        self._entry.focus_set()

    def _copy(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        status = getattr(self.app, "_status", None)
        if status:
            status(f"Copied {text}")
