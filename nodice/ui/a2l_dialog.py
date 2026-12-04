"""Pick Logger parameters from an A2L, optionally porting addresses to your binary."""

import os
import re
import tkinter as tk
from tkinter import filedialog, ttk

import customtkinter as ctk

from .. import a2l as a2l_mod
from .. import xref
from ..xref import parse_proven
from ..paths import xref_cache_dir
from .icon import apply_popup_icon

COLS = ("name", "addr", "size", "signed", "factor", "offset", "unit", "desc")
HDRS = ("Name", "A2L address", "Size", "Signed", "Factor", "Offset", "Unit", "Description")
WIDTHS = (170, 95, 45, 55, 95, 65, 70, 520)


INPUT_HINT = re.compile(r"analog|analogue|\bCAN\b", re.I)


class ProvenDialog(ctk.CTkToplevel):
    """Edit the 'proven on your car' list: one 'name address' per line."""

    def __init__(self, parent, text):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("Labels proven on your car")
        self.geometry("520x420")
        self.transient(parent)
        self._text = None
        ctk.CTkLabel(self, text="One label per line: A2L name, then the address in YOUR binary\n"
                                "that you've confirmed by logging it, e.g.  rpm_w 0x7FB1C4",
                     justify="left", anchor="w").pack(fill="x", padx=14, pady=(12, 4))
        self._box = ctk.CTkTextbox(self, font=ctk.CTkFont(family="Consolas", size=13))
        self._box.pack(fill="both", expand=True, padx=14, pady=4)
        self._box.insert("1.0", text)
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkButton(row, text="Cancel", width=90, fg_color="gray40", command=self.destroy).pack(side="right")
        ctk.CTkButton(row, text="Save", width=90, command=self._save).pack(side="right", padx=8)

    def _save(self):
        self._text = self._box.get("1.0", "end")
        self.destroy()

    def _prepare(self, porter, known):
        """First port for this pair of binaries: cross-reference every label
        (about half a minute) on a worker thread, then add the picks."""
        import threading
        if getattr(self, "_preparing", False):
            return
        self._preparing = True
        state = {"msg": "Cross-referencing every label (about 30 s, once per pair of binaries)…", "done": False,
                 "error": None}

        def work():
            try:
                if porter.load_cache(xref_cache_dir(), known):
                    return
                porter.prepare(known, lambda m: state.update(msg=m + " (about 30 s, once)"))
                try:
                    porter.save_cache(xref_cache_dir(), known)
                except OSError:
                    pass
            except Exception as exc:  # noqa: BLE001 - shown to the user
                state["error"] = exc
            state["done"] = True

        def poll():
            if not self.winfo_exists():
                return
            self._busy(state["msg"])
            if not state["done"]:
                self.after(250, poll)
                return
            self._preparing = False
            if state["error"] is not None:
                self._busy(f"Cross-referencing failed: {state['error']}")
            else:
                self._add()
        threading.Thread(target=work, daemon=True).start()
        poll()

    def show(self):
        self.grab_set()
        self.wait_window()
        return self._text


class A2LState:
    """What stays loaded between openings of the picker."""

    def __init__(self):
        self.a2l = None
        self.a2l_path = ""
        self.master = None
        self.master_path = ""
        self.target = None
        self.target_path = ""
        self._porter = None
        self.proven = {}            # label name -> address in YOUR binary, proven on the car

    def proven_pairs(self):
        """{A2L address: your address} for proven labels the A2L knows."""
        out = {}
        for name, addr in self.proven.items():
            m = self.a2l.get(name) if self.a2l else None
            if m is not None:
                out[m.address] = addr
        return out

    def porter(self):
        """One Porter per master/target pair (and proven list), so its work is reused."""
        if self.master is None or self.target is None:
            return None
        pairs = self.proven_pairs()
        p = self._porter
        if p is None or p.master is not self.master or p.target is not self.target or p.confirmed != pairs:
            p = self._porter = xref.Porter(self.master, self.target, pairs)
        return p

    def known_addresses(self):
        return sorted({m.address for m in self.a2l.measurements}) if self.a2l else []


class A2LPicker(ctk.CTkToplevel):
    """Call .show() -> list of LogParameter to add (may be empty)."""

    def __init__(self, parent, state):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("Add parameters from an A2L")
        self.geometry("1180x700")
        self._st = state
        self.result = []
        self._shown = []

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkButton(top, text="\U0001f4c2  Load A2L…", width=120, command=self._load_a2l).pack(side="left")
        self._a2l_lbl = ctk.CTkLabel(top, text="", text_color="gray65", anchor="w")
        self._a2l_lbl.pack(side="left", padx=10, fill="x", expand=True)

        port = ctk.CTkFrame(self, corner_radius=8)
        port.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(port, text="Port addresses to your software (optional)",
                     font=ctk.CTkFont(size=14, weight="bold")).grid(row=0, column=0, columnspan=3, sticky="w", padx=10, pady=(8, 0))
        ctk.CTkLabel(port, text="An A2L's RAM addresses only fit the binary it was made for. Load that binary "
                     "(master) and yours, and NoDiCE finds each label in yours by matching the code that uses it. "
                     "Check ported values on the car before trusting them.",
                     text_color="gray65", wraplength=1100, justify="left").grid(row=1, column=0, columnspan=3, sticky="w", padx=10)
        self._master_lbl = self._bin_row(port, 2, "Master .bin (matches the A2L):", self._load_master)
        self._target_lbl = self._bin_row(port, 3, "Your .bin:", self._load_target)
        ctk.CTkLabel(port, text="Proven on your car:", width=220, anchor="w").grid(row=4, column=0, sticky="w", padx=10, pady=(4, 8))
        ctk.CTkButton(port, text="Edit…", width=80, command=self._edit_proven).grid(row=4, column=1, padx=4, pady=(4, 8))
        self._proven_lbl = ctk.CTkLabel(port, text="", text_color="gray65", anchor="w")
        self._proven_lbl.grid(row=4, column=2, sticky="w", padx=6, pady=(4, 8))
        port.grid_columnconfigure(2, weight=1)

        srow = ctk.CTkFrame(self, fg_color="transparent")
        srow.pack(fill="x", padx=14, pady=(8, 4))
        ctk.CTkLabel(srow, text="Search:").pack(side="left")
        self._q = tk.StringVar()
        entry = ctk.CTkEntry(srow, textvariable=self._q, width=360, placeholder_text="name or words, e.g. nmot  or  boost pressure")
        entry.pack(side="left", padx=8)
        self._q.trace_add("write", lambda *_a: self._schedule_search())
        self._count_lbl = ctk.CTkLabel(srow, text="", text_color="gray60")
        self._count_lbl.pack(side="left", padx=8)

        frame = ctk.CTkFrame(self, corner_radius=8)
        frame.pack(fill="both", expand=True, padx=14, pady=4)
        self.tree = ttk.Treeview(frame, columns=COLS, show="headings", selectmode="extended", style="Volvo.Treeview")
        for c, h, w in zip(COLS, HDRS, WIDTHS):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=30, stretch=(c == "desc"), anchor="w")
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew"); vsb.grid(row=0, column=1, sticky="ns")
        frame.grid_rowconfigure(0, weight=1); frame.grid_columnconfigure(0, weight=1)
        self.tree.bind("<Double-Button-1>", lambda _e: self._add())

        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(fill="x", padx=14, pady=(4, 12))
        self._msg = ctk.CTkLabel(bottom, text="", text_color="gray70", anchor="w", justify="left", wraplength=800)
        self._msg.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(bottom, text="Close", width=90, fg_color="gray40", command=self.destroy).pack(side="right")
        ctk.CTkButton(bottom, text="＋  Add selected", width=140, command=self._add).pack(side="right", padx=8)

        self._after = None
        self._refresh_labels()
        self._search()
        entry.focus_set()
        self.after(150, self._reload_last)

    # -- loading ----------------------------------------------------------------
    def _open(self, **kw):
        """Open dialog that starts in (and remembers) NoDiCE's last used folder."""
        ask = getattr(self.master, "_ask_open", None)
        return ask(parent=self, **kw) if ask else filedialog.askopenfilename(parent=self, **kw)

    def _bin_row(self, parent, row, text, cmd):
        ctk.CTkLabel(parent, text=text, width=220, anchor="w").grid(row=row, column=0, sticky="w", padx=10, pady=4)
        ctk.CTkButton(parent, text="Browse…", width=80, command=cmd).grid(row=row, column=1, padx=4, pady=4)
        lbl = ctk.CTkLabel(parent, text="", text_color="gray65", anchor="w")
        lbl.grid(row=row, column=2, sticky="w", padx=6)
        return lbl

    def _busy(self, text):
        self._msg.configure(text=text)
        self.update_idletasks()

    def _remember_path(self, key, path):
        st = self._settings()
        if st is not None:
            st.set(key, path)
            st.save()

    def _reload_last(self):
        """Open the A2L and binaries used last time, so they needn't be picked again."""
        st = self._settings()
        if st is None:
            return
        if self._st.a2l is None and os.path.isfile(st.get("xref_a2l") or ""):
            self._load_a2l(st.get("xref_a2l"))
        for attr in ("master", "target"):
            path = st.get("xref_" + attr) or ""
            if getattr(self._st, attr) is None and os.path.isfile(path):
                self._load_bin(attr, path)

    def _load_a2l(self, path=None):
        path = path or self._open(filetypes=[("A2L", "*.a2l"), ("All files", "*.*")])
        if not path:
            return
        self._busy("Reading the A2L (a few seconds for a big one)…")
        try:
            self._st.a2l = a2l_mod.load(path)
            self._st.a2l_path = path
            self._remember_path("xref_a2l", path)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self._busy(f"Couldn't read that A2L: {exc}")
            return
        self._busy("")
        self._refresh_labels()
        self._search()

    def _load_bin(self, attr, path=None):
        path = path or self._open(filetypes=[("Binary", "*.bin *.bdc *.m01 *.ori"), ("All files", "*.*")])
        if not path:
            return
        self._busy("Reading the binary…")
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            setattr(self._st, attr, xref.Binary(data))
            setattr(self._st, attr + "_path", path)
            self._remember_path("xref_" + attr, path)
        except Exception as exc:  # noqa: BLE001
            self._busy(f"Couldn't read that binary: {exc}")
            return
        self._busy("")
        self._refresh_labels()

    def _load_master(self):
        self._load_bin("master")

    def _load_target(self):
        self._load_bin("target")

    def _settings(self):
        return getattr(self.master, "settings", None)

    def _edit_proven(self):
        current = "\n".join(f"{n} 0x{a:06X}" for n, a in self._st.proven.items())
        text = ProvenDialog(self, current).show()
        if text is None:
            return
        proven, bad = parse_proven(text)
        self._st.proven = proven
        st = self._settings()
        if st is not None:
            st.set("xref_proven", {n: f"0x{a:06X}" for n, a in proven.items()})
            st.save()
        self._refresh_labels()
        unknown = [n for n in proven if self._st.a2l and not self._st.a2l.get(n)]
        msg = []
        if bad:
            msg.append("Couldn't read: " + ", ".join(bad[:5]))
        if unknown:
            msg.append("Not in this A2L: " + ", ".join(unknown[:5]))
        self._busy("  ".join(msg))

    def _refresh_labels(self):
        s = self._st
        if not s.proven:
            st = self._settings()
            saved = st.get("xref_proven") if st is not None else None
            if isinstance(saved, dict):
                s.proven, _bad = parse_proven("\n".join(f"{k} {v}" for k, v in saved.items()))
        self._proven_lbl.configure(
            text=(", ".join(f"{n} = 0x{a:06X}" for n, a in s.proven.items()) if s.proven else
                  "none yet. Add labels you've checked by logging them; they anchor the matching "
                  "and are used as given."))
        if s.a2l:
            a = s.a2l
            self._a2l_lbl.configure(text=f"{os.path.basename(s.a2l_path)}  -  {a.project}  {a.ecu}  -  "
                                         f"{len(a.measurements):,} RAM labels")
        else:
            self._a2l_lbl.configure(text="No A2L loaded yet.")
        for lbl, b, p in ((self._master_lbl, s.master, s.master_path), (self._target_lbl, s.target, s.target_path)):
            if b is None:
                lbl.configure(text="not loaded")
            else:
                r13 = b.bases.get(13)
                lbl.configure(text=f"{os.path.basename(p)}" + (f"  (r13 = 0x{r13:X})" if r13 is not None else
                                                                 "  (couldn't find r13 - porting may fail)"))
        if s.a2l and s.master is not None and s.a2l.epk:
            epk = s.a2l.epk.encode("latin-1", "replace")
            if epk not in s.master.data:
                self._busy("Warning: the master .bin doesn't contain this A2L's ID string "
                           f"({s.a2l.epk}), so it may not be the matching binary.")

    # -- search -----------------------------------------------------------------
    def _schedule_search(self):
        if self._after is not None:
            self.after_cancel(self._after)
        self._after = self.after(200, self._search)

    def _search(self):
        self._after = None
        self.tree.delete(*self.tree.get_children())
        if not self._st.a2l:
            self._count_lbl.configure(text="")
            return
        self._shown = self._st.a2l.search(self._q.get(), limit=500)
        for i, m in enumerate(self._shown):
            self.tree.insert("", "end", iid=str(i), values=(
                m.name, f"0x{m.address:06X}", m.size, "yes" if m.signed else "no",
                f"{m.factor:.7g}" if m.scaled else "raw", f"{m.offset:.6g}", m.unit, m.description))
        total = len(self._st.a2l.measurements)
        self._count_lbl.configure(text=f"{len(self._shown)} shown of {total:,}"
                                       + (" (first 500, type more to narrow)" if len(self._shown) == 500 else ""))

    # -- add ----------------------------------------------------------------------
    def _add(self):
        picks = [self._shown[int(i)] for i in self.tree.selection()]
        if not picks:
            self._busy("Select one or more rows first (Ctrl/Shift-click for several).")
            return
        s = self._st
        porter = s.porter()
        port = porter is not None
        if port:
            known = s.known_addresses()
            if not porter.prepared:
                self._prepare(porter, known)
                return
        added, missed = [], []
        for m in picks:
            prm = m.to_parameter()
            if port:
                res = porter.port(m.address, known)
                conf = xref.confidence(res)
                if res["address"] is None:
                    missed.append(f"{m.name} ({conf})")
                    continue
                prm.addr = res["address"]
                prm.match = conf.split(":")[0]
                if prm.match in ("high", "medium") and INPUT_HINT.search(m.description or ""):
                    prm.description += " [sensor/CAN input: the wiring can differ between cars, check it]"
                how = ("proven on your car" if res.get("confirmed") else
                       f"{res['votes']} code matches" if res["votes"] else
                       f"placed by layout between 0x{res['layout'][0]:06X} and 0x{res['layout'][1]:06X}")
                prm.description = (prm.description + " " if prm.description else "") + f"[ported: {how}]"
            added.append(prm)
        self.result += added
        text = f"Added {len(added)} parameter(s)."
        if port:
            text += " Addresses were ported to your binary."
        if missed:
            text += " Not added (couldn't port): " + ", ".join(missed[:6]) + ("…" if len(missed) > 6 else "")
        self._busy(text)

    def _prepare(self, porter, known):
        """First port for this pair of binaries: cross-reference every label
        (about half a minute) on a worker thread, then add the picks."""
        import threading
        if getattr(self, "_preparing", False):
            return
        self._preparing = True
        state = {"msg": "Cross-referencing every label (about 30 s, once per pair of binaries)…", "done": False,
                 "error": None}

        def work():
            try:
                if porter.load_cache(xref_cache_dir(), known):
                    return
                porter.prepare(known, lambda m: state.update(msg=m + " (about 30 s, once)"))
                try:
                    porter.save_cache(xref_cache_dir(), known)
                except OSError:
                    pass
            except Exception as exc:  # noqa: BLE001 - shown to the user
                state["error"] = exc
            state["done"] = True

        def poll():
            if not self.winfo_exists():
                return
            self._busy(state["msg"])
            if not state["done"]:
                self.after(250, poll)
                return
            self._preparing = False
            if state["error"] is not None:
                self._busy(f"Cross-referencing failed: {state['error']}")
            else:
                self._add()
        threading.Thread(target=work, daemon=True).start()
        poll()

    def show(self):
        self.grab_set()
        self.wait_window()
        return self.result
