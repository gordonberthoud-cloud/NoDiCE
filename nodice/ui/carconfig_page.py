"""Car Config page: read and decode the CEM's car configuration (read-only).

The CEM holds the car's programmed configuration -- tyre size, trip computer,
language, lights, locking and ~90 more. This page asks the CEM for it (D2
B9 FB = identity, B9 FC = car configuration) and decodes every byte into plain
English (nodice/car_config.py). It never writes: changing any of it needs the
car's CEM PIN and a write command NoDiCE doesn't have, so this only reads.
"""

import tkinter as tk
from tkinter import ttk

import customtkinter as ctk

from .. import operations
from ..platforms import registry as platforms
from . import theme
from .treeutil import enable_autosize
from .widgets import heading

COLS = ("name", "value")
HDRS = ("Setting", "Value")
WIDTHS = (300, 360)


class CarConfigPage(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, corner_radius=12)
        self.app = app

        row, _sub = heading(
            self, "Car config",
            "Read the car's configuration from the CEM. Reading changes nothing.")
        app.car_chip(row)

        note = ("Read-only. These settings live in the CEM. Changing any of them (tyre size included) "
                "needs the car's own CEM PIN and a write command NoDiCE doesn't have, so this page only "
                "reads and decodes them.")
        self._note = ctk.CTkLabel(self, text=note, justify="left", wraplength=840,
                                  text_color=theme.MUTED, font=ctk.CTkFont(size=12))
        self._note.pack(anchor="w", padx=18, pady=(0, 2))
        self._plat_note = ctk.CTkLabel(self, text="", justify="left", wraplength=840,
                                       text_color=theme.AMBER, font=ctk.CTkFont(size=12))
        self._plat_note.pack(anchor="w", padx=18, pady=(0, 4))

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(4, 4))
        read = ctk.CTkButton(top, text="Read car config", width=140, height=32, command=self._read)
        read.pack(side="left")
        app._gate(read, "log")
        self._summary = ctk.CTkLabel(top, text="", font=ctk.CTkFont(size=13))
        self._summary.pack(side="left", padx=14)
        self._raw_btn = ctk.CTkButton(top, text="Raw bytes  ▸", width=110, height=32,
                                      fg_color="transparent", border_width=1, border_color=theme.GRIP,
                                      text_color=("gray10", "gray90"), hover_color=("gray80", "gray28"),
                                      command=self._toggle_raw)
        self._raw_btn.pack(side="right")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=4)
        tree_frame = ctk.CTkFrame(body, corner_radius=8)
        tree_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_frame, columns=COLS, show="tree headings",
                                 selectmode="browse", style="Volvo.Treeview", height=16)
        self.tree.heading("#0", text="")
        self.tree.column("#0", width=22, minwidth=22, stretch=False, anchor="center")
        for col, hdr, w in zip(COLS, HDRS, WIDTHS):
            self.tree.heading(col, text=hdr)
            self.tree.column(col, width=w, minwidth=60, stretch=(col == "value"), anchor="w")
        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        self._apply_tags()
        enable_autosize(self.tree)

        self._raw = ctk.CTkTextbox(self, height=90, wrap="word",
                                   font=ctk.CTkFont(family="Consolas", size=12))
        self._raw_shown = False

        self.refresh_platform(getattr(app, "selected_platform", lambda: platforms.DEFAULT)())
        self._placeholder()
        theme.follow(self._apply_tags)

    # -- helpers ------------------------------------------------------------------
    def _apply_tags(self):
        p = theme.pal()
        self.tree.tag_configure("section", foreground=p["tx"])
        self.tree.tag_configure("muted", foreground=p["disabled"])
        self.tree.tag_configure("warn", foreground=p["warn"])
        self.tree.tag_configure("normal", foreground=p["tree_fg"])

    def _placeholder(self):
        self.tree.delete(*self.tree.get_children())
        self.tree.insert("", "end", text="", values=("Press “Read car config”.", ""), tags=("muted",))

    def refresh_platform(self, plat):
        """Non-P1 D2 cars read the same way, but the option names are the P1
        family's, so warn when the selected car isn't one of those."""
        p1_family = plat in ("P1",)
        if p1_family:
            self._plat_note.configure(text="")
        else:
            self._plat_note.configure(
                text=f"The option names below are for the P1 family (S40 / V50 / C30 / C70). "
                     f"{platforms.label(plat)} reads the same way, but its configuration layout can "
                     f"differ, so treat the decoded names with care.")

    # -- action -------------------------------------------------------------------
    def _read(self):
        app = self.app
        device, pins = app.selected_device(), app.selected_pins()

        def work():
            res = operations.read_car_config(device, pins, app._cb_status())
            app._post("carconfig_result", res)
        app._run(work, log="carconfig")

    def _toggle_raw(self):
        self._raw_shown = not self._raw_shown
        if self._raw_shown:
            self._raw.pack(fill="x", expand=False, padx=16, pady=(0, 10))
            self._raw_btn.configure(text="Raw bytes  ▾")
        else:
            self._raw.pack_forget()
            self._raw_btn.configure(text="Raw bytes  ▸")

    # -- results ------------------------------------------------------------------
    def log(self, text):
        """Worker errors land in the table as a muted row."""
        self.tree.insert("", "end", text="", values=(text, ""), tags=("warn",))

    def _tag_for(self, status, verified):
        if status in ("not_set", "unmapped"):
            return "muted"
        if status == "unknown_value":
            return "warn"
        if not verified:
            return "muted"
        return "normal"

    def show(self, res):
        self.tree.delete(*self.tree.get_children())

        ident = res.get("identity")
        if ident:
            sec = self.tree.insert("", "end", text="", values=("VEHICLE IDENTITY", ""), tags=("section",))
            if ident.get("vin"):
                self.tree.insert(sec, "end", text="", values=("VIN", ident["vin"]), tags=("normal",))
            for label, value in ident.get("fields", []):
                if label == "VIN":
                    continue
                self.tree.insert(sec, "end", text="", values=(label, value), tags=("normal",))
            self.tree.item(sec, open=True)
        elif res.get("identity_error"):
            self.log(f"Couldn't read vehicle identity: {res['identity_error']}")

        cfg = res.get("config")
        if cfg:
            sec = self.tree.insert("", "end", text="", values=("CAR CONFIGURATION", ""), tags=("section",))
            for it in cfg["items"]:
                if it["status"] == "header":
                    continue
                tag = self._tag_for(it["status"], it["verified"])
                mark = "" if it["verified"] or it["status"] == "unmapped" else "•"
                self.tree.insert(sec, "end", text=mark,
                                 values=(it["name"], it["value"]), tags=(tag,))
            self.tree.item(sec, open=True)
            self._summary.configure(
                text=(f"Decoded {cfg['n_known']} settings fully"
                      + (f", {cfg['n_unknown']} with an unrecognised value" if cfg['n_unknown'] else "")
                      + (f", {cfg['n_unmapped']} byte(s) with no known setting" if cfg['n_unmapped'] else "")
                      + f"  ·  {cfg['n_bytes']} bytes total"))
        elif res.get("config_error"):
            self.log(f"Couldn't read the car configuration: {res['config_error']}")
            self._summary.configure(text="")

        raw_lines = []
        if res.get("identity_raw") is not None:
            raw_lines.append("Identity (B9 FB):\n" + " ".join(f"{b:02X}" for b in res["identity_raw"]))
        if res.get("config_raw") is not None:
            raw_lines.append("Car config (B9 FC):\n" + " ".join(f"{b:02X}" for b in res["config_raw"]))
        self._raw.configure(state="normal")
        self._raw.delete("1.0", "end")
        self._raw.insert("1.0", "\n\n".join(raw_lines) or "(nothing read)")
        self._raw.configure(state="disabled")

        if not cfg and not ident:
            self.app._status("Car config read failed; see the rows.")
        else:
            self.app._status("Car config read.")
