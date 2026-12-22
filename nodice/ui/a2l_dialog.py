"""Pick Logger parameters from an A2L and find them in your own binary.

With NoDiCE's built-in A2L (Ford Focus RS ME9.0C P050F100) you only load
your own .bin: each label is found by matching the code that uses it against
the built-in Ford and Volvo P010BC00 masters. With another A2L you also load
the binary that A2L was made for (the "master").
"""

import os
import re
import threading
import tkinter as tk
from tkinter import filedialog, ttk

import customtkinter as ctk

from .. import a2l as a2l_mod
from .. import autoport, share, xref
from ..platforms import registry as platforms
from ..paths import xref_cache_dir
from ..xref import parse_proven
from ..logging_params import clash
from .treeutil import enable_autosize
from .icon import apply_popup_icon
from . import placement

COLS = ("logged", "name", "addr", "size", "signed", "factor", "offset", "unit", "desc")
HDRS = ("In logger", "Name", "A2L address", "Size", "Signed", "Factor", "Offset", "Unit", "Description")
WIDTHS = (75, 170, 95, 45, 55, 95, 65, 70, 520)
BUILTIN = autoport.BUILTIN_A2L_NAME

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
        ctk.CTkButton(row, text="Cancel", width=90, fg_color=("gray55", "gray40"), command=self.destroy).pack(side="right")
        ctk.CTkButton(row, text="Save", width=90, command=self._save).pack(side="right", padx=8)

    def _save(self):
        self._text = self._box.get("1.0", "end")
        self.destroy()

    def show(self):
        placement.place(self, self.master, "a2l_proven")
        self.grab_set()
        self.wait_window()
        return self._text


class ArrayDialog(ctk.CTkToplevel):
    """An A2L label that holds several values (e.g. wkr: one per cylinder).
    Tick the ones to add; each becomes its own row, wkr[0], wkr[1], ..."""

    def __init__(self, parent, m):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title(f"{m.name} has {m.array_size} values")
        self.resizable(False, False)
        self.transient(parent)
        self.result = None
        n = m.array_size
        ctk.CTkLabel(self, text=f"{m.name} holds {n} values", font=ctk.CTkFont(size=16, weight="bold"),
                     anchor="w").pack(fill="x", padx=18, pady=(16, 4))
        hint = (f"{m.description}\n\nEach one is {m.size} byte{'s' if m.size > 1 else ''}, one after the other: "
                f"{m.name}[0] is at the label's address, {m.name}[1] is {m.size} byte{'s' if m.size > 1 else ''} "
                "later, and so on. They all use the same scaling.")
        if a2l_mod.cylinder_for(m, 0) is not None:
            order = "-".join(str(c) for c in a2l_mod.FIRING_ORDER[n])
            hint += (f"\n\nBosch counts per-cylinder values in firing order ({order} assumed), so each "
                     "box shows the physical cylinder too. The cylinder is added to each row's description.")
        ctk.CTkLabel(self, text=hint, wraplength=470, justify="left", anchor="w",
                     text_color=("gray30", "gray70")).pack(fill="x", padx=18)
        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.pack(fill="x", padx=18, pady=10)
        self._vars = []
        cols = 4 if n > 8 else min(n, 5)
        for i in range(min(n, 64)):
            v = tk.BooleanVar(value=True)
            self._vars.append(v)
            cyl = a2l_mod.cylinder_for(m, i)
            ctk.CTkCheckBox(grid, text=f"{m.name}[{i}]" + (f"  cyl {cyl}" if cyl else ""), variable=v,
                            width=110).grid(
                row=i // cols, column=i % cols, sticky="w", padx=4, pady=3)
        if n > 64:
            ctk.CTkLabel(self, text=f"(only the first 64 of {n} are offered)", text_color=("gray38", "gray60")).pack(anchor="w", padx=18)
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(4, 14))
        ctk.CTkButton(row, text="Add ticked", width=120, command=self._ok).pack(side="right")
        ctk.CTkButton(row, text="Cancel", width=90, fg_color=("gray55", "gray40"), command=self.destroy).pack(side="right", padx=8)
        ctk.CTkButton(row, text="All", width=60, fg_color=("gray52", "gray35"),
                      command=lambda: [v.set(True) for v in self._vars]).pack(side="left")
        ctk.CTkButton(row, text="None", width=60, fg_color=("gray52", "gray35"),
                      command=lambda: [v.set(False) for v in self._vars]).pack(side="left", padx=6)

    def _ok(self):
        self.result = [i for i, v in enumerate(self._vars) if v.get()]
        self.destroy()

    def show(self):
        placement.place(self, self.master, "a2l_array")
        self.grab_set()
        self.wait_window()
        return self.result


class ShareDialog(ctk.CTkToplevel):
    """Asked once per new binary before it's cross-referenced (when sharing is set up)."""

    TEXT = ("To expand NoDiCE's logging support, this file will be shared with NoDiCE: "
            "the binary itself and the labels NoDiCE finds in it.\n\n"
            "An ECU read is your car's software and can contain your VIN. Nothing else "
            "about you or your computer is sent. You can still continue without sharing.")

    def __init__(self, parent, file_name):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("Share this binary with NoDiCE?")
        self.geometry("560x300")
        self.resizable(False, False)
        self.transient(parent)
        self.choice = "skip"
        self._remember = tk.BooleanVar(value=False)
        ctk.CTkLabel(self, text=f"Share {file_name}?", font=ctk.CTkFont(size=16, weight="bold"),
                     anchor="w").pack(fill="x", padx=18, pady=(16, 6))
        ctk.CTkLabel(self, text=self.TEXT, wraplength=520, justify="left", anchor="w").pack(fill="x", padx=18)
        ctk.CTkCheckBox(self, text="Remember my choice", variable=self._remember).pack(anchor="w", padx=18, pady=12)
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(0, 14))
        ctk.CTkButton(row, text="Share and continue", width=170,
                      command=lambda: self._done("share")).pack(side="right")
        ctk.CTkButton(row, text="Continue without sharing", width=190, fg_color=("gray55", "gray40"),
                      command=lambda: self._done("skip")).pack(side="right", padx=8)

    def _done(self, choice):
        self.choice = choice
        self.destroy()

    def show(self):
        placement.place(self, self.master, "a2l_share")
        self.grab_set()
        self.wait_window()
        return self.choice, bool(self._remember.get())


class A2LState:
    """What stays loaded between openings of the picker."""

    def __init__(self, platform=platforms.DEFAULT):
        self.platform = platform
        self.a2l = None
        self.a2l_path = ""
        self.master = None            # only for an A2L that isn't the built-in one
        self.master_path = ""
        self.target = None            # the user's own binary
        self.target_path = ""
        self.target_data = b""
        self.proven = {}              # label name -> address in YOUR binary, proven on the car
        self._engine = None
        self.share_asked = set()      # file hashes already asked about this session

    @property
    def builtin(self):
        return self.a2l_path == BUILTIN

    @property
    def builtin_allowed(self):
        """NoDiCE's own A2L only belongs to the platforms it was made for."""
        return self.platform in platforms.BUILTIN_A2L and autoport.available()

    def saved_a2l(self, settings):
        """This platform's remembered A2L: a path, BUILTIN, or ''."""
        saved = (settings.get("a2l_by_platform") if settings is not None else None) or {}
        path = saved.get(self.platform, "")
        if not path and self.platform == platforms.DEFAULT and settings is not None:
            path = settings.get("xref_a2l") or ""          # chosen before platforms existed (v0.3.5/6)
        if path == BUILTIN:
            return BUILTIN if self.builtin_allowed else ""
        if path and os.path.isfile(path):
            return path
        return BUILTIN if self.builtin_allowed else ""

    def load_saved_a2l(self, settings):
        """Load this platform's A2L if one is known. True if an A2L is loaded."""
        if self.a2l is not None:
            return True
        which = self.saved_a2l(settings)
        if which == BUILTIN:
            self.a2l, self.a2l_path = autoport.builtin_a2l(), BUILTIN
        elif which:
            self.a2l, self.a2l_path = a2l_mod.load(which), which
        return self.a2l is not None

    def proven_pairs(self):
        """{A2L address: your address} for proven labels the A2L knows."""
        out = {}
        for name, addr in self.proven.items():
            m = self.a2l.get(name) if self.a2l else None
            if m is not None:
                out[m.address] = addr
        return out

    def known_addresses(self):
        return sorted({m.address for m in self.a2l.measurements}) if self.a2l else []

    def engine(self):
        """What finds labels in the user's .bin: an AutoPorter (built-in A2L and
        no master of your own), a Porter (your A2L + its master), or None."""
        if self.target is None or self.a2l is None:
            return None
        e = self._engine
        if self.builtin and self.master is None:
            if not isinstance(e, autoport.AutoPorter) or e.target is not self.target or e.proven != self.proven:
                e = self._engine = autoport.AutoPorter(self.target, self.proven)
            return e
        if self.master is None:
            return None
        pairs = self.proven_pairs()
        if not isinstance(e, xref.Porter) or e.master is not self.master or e.target is not self.target \
                or e.confirmed != pairs:
            e = self._engine = xref.Porter(self.master, self.target, pairs)
        return e

    def find_element(self, m, index):
        """Like find(), for value `index` of an array label: the base is found
        in your binary, then the element sits index x size bytes after it."""
        res = dict(self.find(m))
        if res.get("address") is not None and index:
            res["address"] += index * m.size
            res["how"] = f"{res['how']}; {m.name}[0] + {index * m.size}"
        return res

    def find(self, m):
        """{"address", "match", "how"} for one label, with the engine prepared."""
        e = self._engine
        if isinstance(e, autoport.AutoPorter):
            return e.port(m)
        res = e.port(m.address, self.known_addresses())
        conf = xref.confidence(res)
        if res["address"] is None:
            return {"address": None, "match": "not found", "how": conf.split(":", 1)[-1].strip()}
        how = ("proven on your car" if res.get("confirmed") else
               f"{res['votes']} code matches" if res["votes"] else
               f"placed by layout between 0x{res['layout'][0]:06X} and 0x{res['layout'][1]:06X}")
        return {"address": res["address"], "match": conf.split(":")[0], "how": how}

    def prepare(self, on_status):
        e = self._engine
        if isinstance(e, autoport.AutoPorter):
            e.prepare(xref_cache_dir(), on_status)
            return
        known = self.known_addresses()
        if not e.load_cache(xref_cache_dir(), known):
            e.prepare(known, on_status)
            try:
                e.save_cache(xref_cache_dir(), known)
            except OSError:
                pass


class A2LPicker(ctk.CTkToplevel):
    """Call .show() -> list of LogParameter to add (may be empty)."""

    def __init__(self, parent, state, existing=()):
        super().__init__(parent)
        apply_popup_icon(self)
        from ..platforms import registry as _reg
        self.title(f"Add parameters from an A2L  ({_reg.label(state.platform)})")
        self._existing = list(existing)   # parameters already in the Logger
        self.geometry("1180x720")
        self._st = state
        self.result = []
        self._shown = []
        self._preparing = False

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(top, text="A2L:", font=ctk.CTkFont(weight="bold")).pack(side="left")
        self._a2l_lbl = ctk.CTkLabel(top, text="", text_color=("gray35", "gray65"), anchor="w")
        self._a2l_lbl.pack(side="left", padx=10, fill="x", expand=True)
        if state.builtin_allowed:
            ctk.CTkButton(top, text="Use built-in", width=100, fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                          command=self._use_builtin_a2l).pack(side="right", padx=(6, 0))
        ctk.CTkButton(top, text="\U0001f4c2  Load A2L…", width=130,
                      command=self._load_a2l).pack(side="right")

        port = ctk.CTkFrame(self, corner_radius=8)
        port.pack(fill="x", padx=14, pady=4)
        ctk.CTkLabel(port, text="Find these labels in your software",
                     font=ctk.CTkFont(size=14, weight="bold")).grid(row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(8, 0))
        self._port_note = ctk.CTkLabel(port, text="", text_color=("gray35", "gray65"), wraplength=1100, justify="left")
        self._port_note.grid(row=1, column=0, columnspan=4, sticky="w", padx=10)
        self._target_lbl = self._bin_row(port, 2, "Your .bin:", self._load_target)
        self._master_lbl = self._bin_row(port, 3, "Master .bin:", self._load_master)
        self._master_reset = ctk.CTkButton(port, text="Use built-in", width=100, fg_color=("gray52", "gray35"),
                                           hover_color=("gray45", "gray45"), command=self._use_builtin_master)
        self._master_reset.grid(row=3, column=3, padx=6, pady=4, sticky="e")
        ctk.CTkLabel(port, text="Proven on your car:", width=160, anchor="w").grid(row=4, column=0, sticky="w", padx=10, pady=(4, 8))
        ctk.CTkButton(port, text="Edit…", width=80, command=self._edit_proven).grid(row=4, column=1, padx=4, pady=(4, 8))
        self._proven_lbl = ctk.CTkLabel(port, text="", text_color=("gray35", "gray65"), anchor="w")
        self._proven_lbl.grid(row=4, column=2, sticky="w", padx=6, pady=(4, 8))
        port.grid_columnconfigure(2, weight=1)

        srow = ctk.CTkFrame(self, fg_color="transparent")
        srow.pack(fill="x", padx=14, pady=(8, 4))
        ctk.CTkLabel(srow, text="Search:").pack(side="left")
        self._q = tk.StringVar()
        entry = ctk.CTkEntry(srow, textvariable=self._q, width=360, placeholder_text="name or words, e.g. nmot  or  boost pressure")
        entry.pack(side="left", padx=8)
        self._q.trace_add("write", lambda *_a: self._schedule_search())
        self._count_lbl = ctk.CTkLabel(srow, text="", text_color=("gray38", "gray60"))
        self._count_lbl.pack(side="left", padx=8)

        frame = ctk.CTkFrame(self, corner_radius=8)
        frame.pack(fill="both", expand=True, padx=14, pady=4)
        self.tree = ttk.Treeview(frame, columns=COLS, show="headings", selectmode="extended", style="Volvo.Treeview")
        for c, h, w in zip(COLS, HDRS, WIDTHS):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=30, stretch=(c == "desc"), anchor="w")
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview,
                            style="Volvo.Vertical.TScrollbar")
        self.tree.grid(row=0, column=0, sticky="nsew"); vsb.grid(row=0, column=1, sticky="ns")
        from .treeutil import autohide
        self.tree.configure(yscrollcommand=autohide(vsb))
        frame.grid_rowconfigure(0, weight=1); frame.grid_columnconfigure(0, weight=1)
        self.tree.bind("<Double-Button-1>", lambda _e: self._add())
        enable_autosize(self.tree)

        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(fill="x", padx=14, pady=(4, 12))
        self._msg = ctk.CTkLabel(bottom, text="", text_color=("gray30", "gray70"), anchor="w", justify="left", wraplength=800)
        self._msg.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(bottom, text="Close", width=90, fg_color=("gray55", "gray40"), command=self.destroy).pack(side="right")
        self._add_btn = ctk.CTkButton(bottom, text="＋  Add selected", width=140, command=self._add)
        self._add_btn.pack(side="right", padx=8)

        self._after = None
        self._load_proven()
        self._refresh_labels()
        self._search()
        self.first_focus = entry         # start typing straight away
        entry.focus_set()
        self.after(150, self._reload_last)

    # -- helpers -------------------------------------------------------------------
    def _settings(self):
        return getattr(self.master, "settings", None)

    def _remember(self, key, value):
        st = self._settings()
        if st is not None:
            st.set(key, value)
            st.save()

    def _open(self, key=None, **kw):
        """Open dialog that starts in (and remembers) this button's own last folder."""
        ask = getattr(self.master, "_ask_open", None)
        return ask(key, parent=self, **kw) if ask else filedialog.askopenfilename(parent=self, **kw)

    def _bin_row(self, parent, row, text, cmd):
        ctk.CTkLabel(parent, text=text, width=160, anchor="w").grid(row=row, column=0, sticky="w", padx=10, pady=4)
        ctk.CTkButton(parent, text="Browse…", width=80, command=cmd).grid(row=row, column=1, padx=4, pady=4)
        lbl = ctk.CTkLabel(parent, text="", text_color=("gray35", "gray65"), anchor="w")
        lbl.grid(row=row, column=2, sticky="w", padx=6)
        return lbl

    def _busy(self, text):
        self._msg.configure(text=text)
        self.update_idletasks()

    # -- loading -------------------------------------------------------------------
    def _reload_last(self):
        """Open this platform's A2L (built-in where NoDiCE has one) and the binaries used last time."""
        st = self._settings()
        if self._st.a2l is None:
            self._busy("Reading the A2L…")
            try:
                self._st.load_saved_a2l(st)
            except Exception as exc:  # noqa: BLE001 - shown to the user
                self._busy(f"Couldn't read the A2L: {exc}")
            else:
                self._busy("")
            self._refresh_labels()
            self._search()
        if st is None:
            return
        for attr in ("master", "target"):
            path = st.get("xref_" + attr) or ""
            if getattr(self._st, attr) is None and os.path.isfile(path):
                self._load_bin(attr, path)

    def _remember_a2l(self, which):
        st = self._settings()
        if st is None:
            return
        saved = dict(st.get("a2l_by_platform") or {})
        saved[self._st.platform] = which
        self._remember("a2l_by_platform", saved)

    def _use_builtin_a2l(self):
        self._busy("Reading the built-in A2L…")
        try:
            self._st.a2l = autoport.builtin_a2l()
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self._busy(f"Couldn't read the built-in A2L: {exc}")
            return
        self._st.a2l_path = BUILTIN
        self._remember_a2l(BUILTIN)
        self._busy("")
        self._refresh_labels()
        self._search()

    def _load_a2l(self, path=None):
        path = path or self._open("a2l:a2l", filetypes=[("A2L", "*.a2l"), ("All files", "*.*")])
        if not path:
            return
        self._busy("Reading the A2L (a few seconds for a big one)…")
        try:
            self._st.a2l = a2l_mod.load(path)
            self._st.a2l_path = path
            self._remember_a2l(path)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self._busy(f"Couldn't read that A2L: {exc}")
            return
        self._busy("")
        self._refresh_labels()
        self._search()

    def _load_bin(self, attr, path=None):
        path = path or self._open(f"a2l:{attr}", filetypes=[("Binary", "*.bin *.bdc *.m01 *.ori"), ("All files", "*.*")])
        if not path:
            return
        self._busy("Reading the binary…")
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            setattr(self._st, attr, xref.Binary(data[:0x200000]))
            setattr(self._st, attr + "_path", path)
            if attr == "target":
                self._st.target_data = data
            self._remember("xref_" + attr, path)
        except Exception as exc:  # noqa: BLE001
            self._busy(f"Couldn't read that binary: {exc}")
            return
        self._busy("")
        self._refresh_labels()

    def _load_master(self):
        self._load_bin("master")

    def _load_target(self):
        self._load_bin("target")

    def _use_builtin_master(self):
        self._st.master, self._st.master_path = None, ""
        self._remember("xref_master", "")
        self._refresh_labels()

    def _load_proven(self):
        if self._st.proven:
            return
        st = self._settings()
        saved = st.get("xref_proven") if st is not None else None
        if isinstance(saved, dict):
            self._st.proven, _bad = parse_proven("\n".join(f"{k} {v}" for k, v in saved.items()))

    def _edit_proven(self):
        current = "\n".join(f"{n} 0x{a:06X}" for n, a in self._st.proven.items())
        text = ProvenDialog(self, current).show()
        if text is None:
            return
        proven, bad = parse_proven(text)
        self._st.proven = proven
        self._remember("xref_proven", {n: f"0x{a:06X}" for n, a in proven.items()})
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
        if s.a2l:
            a = s.a2l
            name = BUILTIN if s.builtin else os.path.basename(s.a2l_path)
            self._a2l_lbl.configure(text=f"{name}  -  {len(a.measurements):,} RAM labels")
        else:
            self._a2l_lbl.configure(text=f"No A2L for {s.platform} yet. Use Load A2L… to add one; "
                                         "NoDiCE remembers it for this platform.")
        if s.builtin:
            note = ("Load your own .bin and NoDiCE finds each label in it by matching the code that uses it, "
                    "against its built-in Ford (this A2L's own software) and Volvo P010BC00 masters. "
                    "Check found values on the car before trusting them.")
        else:
            note = ("This A2L's addresses only fit the binary it was made for. Load that binary (master) and "
                    "yours, and NoDiCE finds each label in yours by matching the code that uses it.")
        self._port_note.configure(text=note)
        self._proven_lbl.configure(
            text=(", ".join(f"{n} = 0x{a:06X}" for n, a in s.proven.items()) if s.proven else
                  "none yet. Add labels you've checked by logging them; they're used as given and help find the rest."))

        def describe(b, p):
            r13 = b.bases.get(13)
            return os.path.basename(p) + (f"  (r13 = 0x{r13:X})" if r13 is not None else
                                          "  (couldn't find r13 - finding labels may fail)")
        self._target_lbl.configure(text=describe(s.target, s.target_path) if s.target is not None else
                                   "not loaded (labels are added with the A2L's own addresses)")
        if s.master is not None:
            self._master_lbl.configure(text=describe(s.master, s.master_path))
            self._master_reset.grid()
        else:
            self._master_lbl.configure(text="built-in: Ford P050F100 + Volvo P010BC00" if s.builtin else
                                       "" if s.a2l is None else
                                       "needed: the binary this A2L was made for")
            self._master_reset.grid_remove()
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
                "✓ yes" if self._in_logger(m) else "",
                m.name + (f"  [×{m.array_size}]" if m.array_size > 1 else ""), f"0x{m.address:06X}", m.size, "yes" if m.signed else "no",
                f"{m.factor:.7g}" if m.scaled else "raw", f"{m.offset:.6g}", m.unit, m.description))
        total = len(self._st.a2l.measurements)
        self._count_lbl.configure(text=f"{len(self._shown)} shown of {total:,}"
                                       + (" (first 500, type more to narrow)" if len(self._shown) == 500 else ""))

    def _in_logger(self, m):
        """Is this label (or any element of it) already in the Logger list?"""
        for p in self._existing + self.result:
            if p.name == m.name or p.name.startswith(m.name + "["):
                return True
            if m.address is not None and p.source_addr is not None and \
                    m.address <= p.source_addr < m.address + m.size * max(1, m.array_size) and \
                    (not (p.bitmask and m.bitmask) or p.bitmask & m.bitmask):
                return True
        return False

    # -- add ----------------------------------------------------------------------
    def _add(self, picks=None):
        if self._preparing:
            return
        picks = picks if picks is not None else [self._shown[int(i)] for i in self.tree.selection()]
        if not picks:
            self._busy("Select one or more rows first (Ctrl/Shift-click for several).")
            return
        s = self._st
        if s.target is not None and s.engine() is None:
            self._busy("To find these labels in your .bin, load the master .bin this A2L was made for "
                       "(or use the built-in A2L).")
            return
        engine = s.engine()
        if engine is not None and not engine.prepared:
            self._prepare(picks)
            return
        added, missed, dupes = [], [], []
        items = []
        for m in picks:
            if m.array_size > 1:
                chosen = ArrayDialog(self, m).show()
                if chosen is None:
                    continue                      # cancelled: skip this label
                items += [(m, i) for i in chosen]
            else:
                items.append((m, None))
        for m, idx in items:
            prm = m.to_parameter(idx)
            if engine is not None:
                res = s.find(m) if idx is None else s.find_element(m, idx)
                if res["address"] is None:
                    missed.append(f"{prm.name} ({res['how'] or 'not found'})")
                    continue
                prm.addr = res["address"]
                prm.match = res["match"]
                if prm.match in ("high", "medium") and INPUT_HINT.search(m.description or ""):
                    prm.description += " [sensor/CAN input: the wiring can differ between cars, check it]"
                prm.description = (prm.description + " " if prm.description else "") + f"[found: {res['how']}]"
            old = clash(prm, self._existing + self.result + added)
            if old is not None:
                dupes.append(f"{prm.name} (same RAM as {old.name})")
                continue
            added.append(prm)
        self.result += added
        text = f"Added {len(added)} parameter(s)."
        if dupes:
            text += (" Already logged, not added again: " + ", ".join(dupes[:6])
                     + ("…" if len(dupes) > 6 else ""))
        if engine is not None:
            text += " Addresses were found in your binary."
        if added or dupes:
            self._search()                         # refresh the "In logger" column
        if missed:
            text += " Not added (not found): " + ", ".join(missed[:6]) + ("…" if len(missed) > 6 else "")
        self._busy(text)

    # -- first cross-reference of a binary (+ optional sharing) --------------------
    def _share_choice(self):
        """'share' / 'skip' for the current binary, asking if needed."""
        s = self._st
        if not share.enabled() or not s.target_data:
            return "skip"
        st = self._settings()
        saved = (st.get("share_choice") if st is not None else "") or ""
        if saved in ("share", "skip"):
            return saved
        key = autoport.file_hash(s.target_data)
        if key in s.share_asked:
            return "skip"
        s.share_asked.add(key)
        choice, remember = ShareDialog(self, os.path.basename(s.target_path)).show()
        if remember:
            self._remember("share_choice", choice)
        return choice

    def _prepare(self, picks):
        """Find every label in this binary once (about 30 s, then cached), then add the picks."""
        s = self._st
        sharing = self._share_choice() == "share"
        self._preparing = True
        self._add_btn.configure(state="disabled")
        state = {"msg": "Finding every label in your binary (about 30 s, only the first time)…",
                 "done": False, "error": None}

        def work():
            try:
                s.prepare(lambda m: state.update(msg=m + " (about 30 s, only the first time)"))
            except Exception as exc:  # noqa: BLE001 - shown to the user
                state["error"] = exc
            finally:
                state["done"] = True

        def poll():
            if not self.winfo_exists():
                return
            self._busy(state["msg"])
            if not state["done"]:
                self.after(250, poll)
                return
            self._preparing = False
            self._add_btn.configure(state="normal")
            if state["error"] is not None:
                self._busy(f"Finding labels failed: {state['error']}")
                return
            if sharing:
                self._share(s)
            self._add(picks)
        threading.Thread(target=work, daemon=True).start()
        poll()

    def _share(self, s):
        names = {}
        for m in s.a2l.measurements:
            names.setdefault(m.name, m)
        results = {n: s.find(m) for n, m in names.items()}
        share.upload_in_background(os.path.basename(s.target_path), s.target_data, results)

    def show(self):
        placement.place(self, self.master, "a2l_picker")
        self.grab_set()
        self.wait_window()
        return self.result
