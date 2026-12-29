"""DTC page: read and clear trouble codes, freeze frame and emissions readiness.

Standard OBD-II (nodice/obd.py) does the emissions side: stored, pending and
permanent codes with plain-English titles, the freeze frame, and the readiness
monitors. Volvo's own D2 code list (AE 11) is read too, with the meanings a
public list gives those codes (nodice/volvo_dtc.py).
"""

import tkinter as tk
from tkinter import ttk

from . import dialogs as messagebox

import customtkinter as ctk

from .. import obd, operations, volvo_dtc
from ..platforms import registry as platforms
from . import theme
from .treeutil import autohide, enable_autosize
from .widgets import SplitPane, heading, menu_button

# Dropdown label for the engine, which gets the full OBD-II report (codes,
# readiness, freeze frame) plus its Volvo D2 codes.
ENGINE_FULL = "Engine (ECM) — full report"

COLS = ("code", "kind", "title")
HDRS = ("Code", "Type", "Title")
WIDTHS = (90, 110, 560)


class DtcPage(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, corner_radius=12)
        self.app = app
        self._rows = {}        # iid -> (code, kind)
        self._p1_ecm = False
        row, _sub = heading(self, "Trouble codes (DTCs)", "Turn the ignition on, then read. Reading changes nothing.")
        app.car_chip(row)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(10, 4))
        ctk.CTkLabel(top, text="Module").pack(side="left")
        self._module_var = tk.StringVar(value=ENGINE_FULL)
        self._module_map = {}   # dropdown label -> (addr, label, bus); engine-full is absent
        self._module_om = ctk.CTkOptionMenu(top, variable=self._module_var, values=[ENGINE_FULL], width=230,
                                            command=lambda _v: app._gates_soon())
        self._module_om.pack(side="left", padx=(6, 12))
        read = ctk.CTkButton(top, text="Read codes", width=120, height=32, command=self._read)
        read.pack(side="left")
        clear = ctk.CTkButton(top, text="Clear codes…", width=120, height=32, fg_color=theme.RED,
                              hover_color=theme.RED_HOVER, command=self._clear)
        clear.pack(side="right")
        for btn in (read, clear):
            app._gate(btn, self._need)
        # Read-only asks of the module picked on the left; filled in by refresh_modules().
        self._more_btn = menu_button(top, "More reads", [], width=120, height=32)
        self._more_btn.pack(side="left", padx=8)
        app._gate(self._more_btn, "log")
        self._mil = ctk.CTkLabel(top, text="", font=ctk.CTkFont(size=15, weight="bold"))
        self._mil.pack(side="left", padx=14)
        self.refresh_modules()

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=4)
        self._left_pane = left_pane = SplitPane(body, app.settings, "dtc_detail", default=190)
        left_pane.pack(side="left", fill="both", expand=True)
        left = ctk.CTkFrame(left_pane.top, corner_radius=8)
        left.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(left, columns=COLS, show="headings", selectmode="browse",
                                 style="Volvo.Treeview", height=10)
        for col, hdr, w in zip(COLS, HDRS, WIDTHS):
            self.tree.heading(col, text=hdr)
            self.tree.column(col, width=w, minwidth=40, stretch=(col == "title"), anchor="w")
        vsb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview, style="Volvo.Vertical.TScrollbar")
        self.tree.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        vsb.grid(row=0, column=1, sticky="ns", pady=4)
        self.tree.configure(yscrollcommand=autohide(vsb))
        left.grid_rowconfigure(0, weight=1)
        left.grid_columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._show_detail())
        enable_autosize(self.tree)
        self._detail = ctk.CTkTextbox(left_pane.bottom, height=40, wrap="word", font=ctk.CTkFont(size=13))
        self._detail.pack(fill="both", expand=True)

        right_pane = SplitPane(body, app.settings, "dtc_freeze", default=260)
        right_pane.configure(width=360)
        right_pane.pack(side="left", fill="y", padx=(8, 0))
        right = right_pane.top
        ctk.CTkLabel(right, text="Emissions readiness", font=ctk.CTkFont(size=14, weight="bold")).pack(
            anchor="w", padx=10, pady=(8, 2))
        self._ready = ctk.CTkTextbox(right, width=340, height=40, wrap="word", font=ctk.CTkFont(family="Consolas", size=12))
        self._ready.pack(fill="both", expand=True, padx=8)
        right = right_pane.bottom
        ctk.CTkLabel(right, text="Freeze frame", font=ctk.CTkFont(size=14, weight="bold")).pack(
            anchor="w", padx=10, pady=(0, 2))
        self._freeze = ctk.CTkTextbox(right, width=340, height=40, wrap="word", font=ctk.CTkFont(family="Consolas", size=12))
        self._freeze.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self._set(self._detail, "Press Read codes. Click a code to see what it means and what usually causes it.")

    # -- helpers ------------------------------------------------------------------
    @staticmethod
    def _set(box, text):
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    def _fit_table(self):
        """Make room for the codes just read (up to 8 rows; the scrollbar does the rest)."""
        rows = min(len(self._rows), 8)
        row_h = int(ttk.Style().lookup("Volvo.Treeview", "rowheight") or 24)
        self._left_pane.at_least((rows + 1) * row_h + 24 if rows else 0)      # + 1: the header

    # -- actions ------------------------------------------------------------------
    def _need(self):
        """What the adapter has to be good for: some modules are on the body bus (ui/limits.py)."""
        mod = self._module_map.get(self._module_var.get())
        return "body" if mod is not None and mod[2] == "ms" else "log"

    def refresh_modules(self):
        """Populate the module dropdown for the selected platform. The engine
        gets the full OBD-II report; body modules (Haldex/DEM, CEM, SRS, ...)
        read their Volvo D2 codes only. Platforms with no D2 modules show just
        the engine."""
        labels = [ENGINE_FULL]
        self._module_map = {}
        try:
            plat = self.app.selected_platform()
        except Exception:  # noqa: BLE001 - very early init
            plat = platforms.DEFAULT
        if platforms.has_cap(plat, "d2dtc"):
            for addr, label, bus in platforms.dtc_modules(plat):
                if addr == 0x7A:
                    continue                     # engine is the full-report entry
                labels.append(label)
                self._module_map[label] = (addr, label, bus)
        if self._module_var.get() not in labels:
            self._module_var.set(ENGINE_FULL)
        self._module_om.configure(values=labels)
        more = [("Read software numbers", self._read_software)]
        # Shown where the platform has a Haldex (DEM, 0x1A) module to ask.
        if platforms.protocol(plat) == "d2" and any(addr == 0x1A for addr, _l, _b in platforms.dtc_modules(plat)):
            more.append(("Haldex (AWD) live data", self._read_haldex_live))
            more.append(("Haldex (AWD): discover live records", self._sweep_haldex))
            # P1 only (the "haldex" cap): the risky bootloader checksum read.
            if platforms.has_cap(plat, "haldex"):
                more.append(("Haldex (AWD): read memory (bootloader, advanced)\u2026",
                             self._read_haldex_flash))
        self._more_btn.menu_entries = more

    def _read(self):
        app = self.app
        device, pins = app.selected_device(), app.selected_pins()
        mod = self._module_map.get(self._module_var.get())
        d2 = platforms.protocol(app.selected_platform()) != "ford"   # Mustang: no Volvo D2 list
        if mod is not None:
            def work_mod():
                res = operations.read_module_dtcs(device, pins, mod, app._cb_status())
                app._post("dtc_module_result", res)
            app._run(work_mod, log="dtc", need=self._need())
            return

        def work():
            res = obd.read_all(device, pins, app._cb_status())
            if d2:   # the Volvo D2 code list doesn't exist on the Ford S197
                try:
                    res["volvo"] = operations.read_volvo_dtcs(device, pins, app._cb_status())
                except Exception as exc:  # noqa: BLE001 - shown, the rest still counts
                    res["volvo_error"] = str(exc)
            app._post("dtc_result", res)
        app._run(work, log="dtc")

    def _clear(self):
        app = self.app
        device, pins = app.selected_device(), app.selected_pins()
        mod = self._module_map.get(self._module_var.get())
        d2 = platforms.protocol(app.selected_platform()) != "ford"   # Mustang: no Volvo D2 list
        if mod is not None:
            if not messagebox.askyesno(
                    "Clear the codes?", parent=self.app,
                    message=f"This clears {mod[1]}'s stored Volvo (D2) codes.\n\n"
                            "Ignition ON. Clear now?"):
                return

            def work_mod():
                out = {"module": mod[1]}
                try:
                    operations.clear_module_dtcs(device, pins, mod, app._cb_status())
                    out["ok"] = True
                except Exception as exc:  # noqa: BLE001
                    out["error"] = str(exc)
                app._post("dtc_module_cleared", out)
            app._run(work_mod, log="dtc", need=self._need())
            return
        if not messagebox.askyesno(
                "Clear the codes?", parent=self.app,
                message="This clears the engine ECU's stored codes, the freeze frame and the check-engine light.\n\n"
                        "It also resets the emissions readiness monitors to \"not ready\": they need a few drive "
                        "cycles to complete again, so don't clear right before an emissions test.\n\n"
                        "Ignition ON, engine OFF. Clear now?"):
            return

        def work():
            out = {}
            try:
                obd.clear_codes(device, pins, app._cb_status())
                out["obd"] = True
            except Exception as exc:  # noqa: BLE001
                out["obd_error"] = str(exc)
            if not d2:
                out["volvo_skipped"] = True
            else:
                try:
                    operations.clear_volvo_dtcs(device, pins, app._cb_status())
                    out["volvo"] = True
                except Exception as exc:  # noqa: BLE001
                    out["volvo_error"] = str(exc)
            app._post("dtc_cleared", out)
        app._run(work, log="dtc")

    def _read_software(self):
        """Read the selected module's software / part numbers (B9 F0)."""
        app = self.app
        device, pins = app.selected_device(), app.selected_pins()
        mod = self._module_map.get(self._module_var.get())
        if mod is None:
            mod = (0x7A, "Engine (ECM)", "hs")   # the full-report entry is the engine
        if platforms.protocol(app.selected_platform()) == "ford":
            app._status("Reading software (D2 B9 F0) is a Volvo feature.")
            return

        def work():
            out = {"label": mod[1]}
            try:
                out.update(operations.read_module_software(device, pins, mod, app._cb_status()))
            except Exception as exc:  # noqa: BLE001
                out["error"] = str(exc)
            app._post("dtc_software_result", out)
        app._run(work, log="dtc", need=self._need())

    def _read_haldex_live(self):
        """Read the Haldex (AWD) live data over D2 (A6 local ids). Read-only."""
        app = self.app
        device, pins = app.selected_device(), app.selected_pins()

        def work():
            out = {}
            try:
                out.update(operations.read_haldex_live(device, pins, app._cb_status()))
            except Exception as exc:  # noqa: BLE001
                out["error"] = str(exc)
            app._post("dtc_haldex_live", out)
        app._run(work, log="dtc")

    def _sweep_haldex(self):
        """Probe the DEM's A6 records to discover which it answers. Read-only."""
        app = self.app
        device, pins = app.selected_device(), app.selected_pins()

        def work():
            out = {}
            try:
                out.update(operations.sweep_haldex_ids(device, pins, on_status=app._cb_status()))
            except Exception as exc:  # noqa: BLE001
                out["error"] = str(exc)
            app._post("dtc_haldex_sweep", out)
        app._run(work, log="dtc")

    def _read_haldex_flash(self):
        """Read Haldex (DEM) memory via the bootloader checksum command. READ-ONLY.

        The one Haldex action that puts the module into its bootloader, so it's
        gated hard: a blunt confirmation and a tiny test range. Unlike the live/
        sweep reads, it is NOT safe to assume it works on a P1.
        """
        app = self.app
        # Wired only for now: see operations.HALDEX_READ_WIRED_ONLY.
        if operations.HALDEX_READ_WIRED_ONLY and (app.wireless_on or app.selected_elm() is not None):
            messagebox.showwarning(
                "Use a wired adapter", parent=self.app,
                message=("The Haldex bootloader read is set to wired-only for now (your MongoosePro or "
                         "Tactrix). Pick the wired adapter on the Connection page and try again."))
            return
        device, pins = app.selected_device(), app.selected_pins()
        if device is None:
            app._status("No adapter selected.")
            return
        if not messagebox.askyesno(
                "Read the Haldex over the bootloader? (advanced, never tested)", parent=self.app,
                message=(
                    "Ignition ON, engine OFF. This puts the car's network to sleep, so the dash goes dark until "
                    "it's done, and the Haldex (AWD / DEM) into its programming bootloader, which "
                    "REBOOTS the module. Then it reads memory by asking for checksums.\n\n"
                    "It is READ-ONLY \u2014 it only ever sends sleep, enter-bootloader, set-address and "
                    "checksum; it never erases or writes.\n\n"
                    "BUT it has NEVER been tried on a Haldex, and no P1 Haldex has ever been dumped, so its "
                    "commands are NOT confirmed for your car. If it is interrupted while the module is in the "
                    "bootloader, cutting the ignition for ~30 seconds should bring it back \u2014 but that is not "
                    "fully proven.\n\n"
                    "Safer first try: a used/spare Haldex on the bench, not the one in your car.\n\n"
                    "It starts with a tiny 64-byte test read and stops at the first odd answer. Every frame "
                    "is logged. Continue?")):
            app._status("Haldex bootloader read cancelled.")
            return

        def work():
            out = {}
            try:
                out.update(operations.read_haldex_flash(
                    device, pins, on_status=app._cb_status(), should_abort=app.stop_flag.is_set))
            except Exception as exc:  # noqa: BLE001
                out["error"] = str(exc)
            app._post("dtc_haldex_flash", out)
        app._run(work, log="dtc", need="read")

    # -- results ------------------------------------------------------------------
    def log(self, text):
        """Errors from the worker land in the detail box."""
        self._detail.configure(state="normal")
        self._detail.insert("end", "\n" + text)
        self._detail.see("end")
        self._detail.configure(state="disabled")

    def cleared(self, out):
        parts = []
        parts.append("OBD-II codes cleared." if out.get("obd") else f"OBD-II clear failed: {out.get('obd_error')}")
        if not out.get("volvo_skipped"):
            parts.append("Volvo code list cleared." if out.get("volvo")
                         else f"Volvo clear (D2) failed: {out.get('volvo_error')}")
        self._set(self._detail, "\n".join(parts) + "\n\nPress Read codes to check.")
        self.app._status(" ".join(parts))

    def show_module(self, res):
        """Show one body module's Volvo D2 codes (no OBD-II report for these)."""
        self.tree.delete(*self.tree.get_children())
        self._rows.clear()
        self._mil.configure(text="")
        label = res.get("label", "Module")
        codes = res.get("codes", [])
        for code in codes:
            iid = self.tree.insert("", "end", values=(code, "Volvo (D2)", volvo_dtc.title(code)))
            self._rows[iid] = (code, "Volvo")
        self._fit_table()
        raw = " ".join(f"{b:02X}" for b in res.get("raw", b""))
        head = (f"{len(codes)} code{'s' if len(codes) != 1 else ''} in {label}."
                if codes else f"No stored codes in {label}.")
        detail = head + "\n\nD2 AE 11 reply: " + (raw or "(empty)") + \
            "\n\nThese are Volvo's own codes. Click one to see what it can mean. " \
            "The same fault often also shows as a standard P-code under the engine report."
        self._set(self._detail, detail)
        self._set(self._ready, f"Readiness monitors are an engine (OBD-II) feature.\nPick “{ENGINE_FULL}” for those.")
        self._set(self._freeze, "The freeze frame is an engine (OBD-II) feature.")
        self.app._status(head)

    def module_cleared(self, out):
        label = out.get("module", "module")
        msg = (f"{label}: codes cleared." if out.get("ok")
               else f"{label}: clear failed: {out.get('error')}")
        self._set(self._detail, msg + "\n\nPress Read codes to check.")
        self.app._status(msg)

    def show_software(self, out):
        """Show a module's software / part-number read (B9 F0)."""
        label = out.get("label", "Module")
        if out.get("error"):
            self._set(self._detail, f"{label}: couldn't read software: {out['error']}")
            self.app._status(f"{label}: software read failed.")
            return
        raw = " ".join(f"{b:02X}" for b in out.get("raw", b""))
        parts = out.get("parts") or []
        text = out.get("text") or ""
        lines = [f"{label} software (D2 B9 F0):", ""]
        lines.append("Part numbers: " + (", ".join(parts) if parts else "(none decoded)"))
        if text:
            lines.append("Text: " + text)
        lines += ["", "Raw reply: " + (raw or "(empty)")]
        self._set(self._detail, "\n".join(lines))
        self.app._status(f"{label}: software read.")

    def show_haldex_live(self, out):
        """Show the Haldex (AWD) live-data read (A6 local ids)."""
        if out.get("error"):
            self._set(self._detail, f"Haldex live data: {out['error']}")
            self.app._status("Haldex live read failed.")
            return
        readings = out.get("readings") or []
        unconfirmed = out.get("unconfirmed") or []
        errors = out.get("errors") or []
        lines = ["Haldex (AWD / DEM) live data \u2014 read-only, never tested on a car:", ""]
        if readings:
            for label, value, unit in readings:
                lines.append(f"  {label:<18}{value:g} {unit}".rstrip())
        else:
            lines.append("  (no confirmed values returned)")
        if unconfirmed:
            lines += ["", "Records that answered but whose layout is NOT confirmed on a P1 "
                      "(raw bytes shown, not decoded):"]
            for local_id, raw in unconfirmed:
                hexed = " ".join(f"{b:02X}" for b in raw) or "(empty)"
                lines.append(f"  A6 00 {local_id:02X}:  {hexed}")
        lines += ["", "These are the records with a proven P1 meaning. To find more live "
                  "records this DEM answers, use \u201cHaldex (AWD): discover live records\u201d."]
        if errors:
            lines += ["", "Reads that didn't answer:"] + [f"  {e}" for e in errors]
        self._set(self._detail, "\n".join(lines))
        self.app._status(f"Haldex live: {len(readings)} value(s).")

    def show_haldex_sweep(self, out):
        """Show the Haldex record-id discovery sweep (A6 00 <id>). Read-only."""
        if out.get("error"):
            self._set(self._detail, f"Haldex record sweep: {out['error']}")
            self.app._status("Haldex sweep failed.")
            return
        found = out.get("found") or []
        empty = out.get("empty") or []
        errors = out.get("errors") or []
        tried = out.get("tried", 0)
        lines = ["Haldex (AWD / DEM) live-record discovery \u2014 read-only, never tested on a car:",
                 f"Probed {tried} record id(s); {len(found)} answered.", ""]
        if found:
            for local_id, raw, known in found:
                hexb = " ".join(f"{b:02X}" for b in raw) or "(no data)"
                tag = f"  [{known}]" if known else "  [meaning UNCONFIRMED]"
                lines.append(f"  A6 00 {local_id:02X}: {hexb}{tag}")
        else:
            lines.append("  (no records answered \u2014 is the DEM awake? ignition in position II)")
        lines += ["",
                  "Only the tagged ids have a proven P1 meaning; the rest are live but "
                  "their meaning/scaling isn't confirmed. Note the value against a known "
                  "driving state (stationary, oil warm, etc.) to work it out."]
        if errors:
            lines += ["", "Odd replies:"] + [f"  {e}" for e in errors]
        self._set(self._detail, "\n".join(lines))
        self.app._status(f"Haldex sweep: {len(found)} of {tried} record(s) answered.")

    def show_haldex_flash(self, out):
        """Show the Haldex bootloader checksum read (0x9C/0xB4). Read-only, never tested."""
        if out.get("error"):
            self._set(self._detail, f"Haldex bootloader read: {out['error']}\n\n"
                      "Nothing was written. Cycle the ignition to be sure the module is back to normal.")
            self.app._status("Haldex bootloader read failed.")
            return
        start = out.get("start", 0)
        data = out.get("data", b"")
        read = out.get("read", len(data))
        length = out.get("length", read)
        lines = ["Haldex (AWD / DEM) bootloader memory read \u2014 READ-ONLY, never tested on a car:",
                 f"Asked for 0x{length:X} byte(s) from 0x{start:X}; got {read}.", ""]
        if data:
            for off in range(0, len(data), 16):
                chunk = data[off:off + 16]
                hexb = " ".join(f"{b:02X}" for b in chunk)
                lines.append(f"  0x{start + off:06X}  {hexb}")
            lines += ["", "Is this real memory? " + out.get("sanity", "")]
        else:
            lines.append("  (no bytes)")
        if out.get("bailed"):
            lines += ["", "Stopped early: " + (out.get("reason") or "")]
        else:
            lines += ["", "Finished the requested range. Nothing was written to the module."]
        if out.get("log"):
            lines += ["", f"Every CAN frame of the attempt was saved to:\n  {out['log']}"]
        self._set(self._detail, "\n".join(lines))
        self.app._status(f"Haldex bootloader read: {read} byte(s)"
                         + (" (stopped early)" if out.get("bailed") else "") + ".")

    def show(self, res):
        self.tree.delete(*self.tree.get_children())
        self._rows.clear()
        # Only a P1 engine ECU's Volvo codes have a known P-code
        self._p1_ecm = self.app.selected_platform() == "P1"
        n = 0
        for key, kind in (("stored", "Stored"), ("pending", "Pending"), ("permanent", "Permanent")):
            for code in res.get(key, []):
                title = obd.describe(code)[0]
                iid = self.tree.insert("", "end", values=(code, kind, title))
                self._rows[iid] = (code, kind)
                n += 1
        volvo = (res.get("volvo") or {}).get("codes", [])
        for code in volvo:
            iid = self.tree.insert("", "end", values=(code, "Volvo (D2)", volvo_dtc.title(code, self._p1_ecm)))
            self._rows[iid] = (code, "Volvo")
            n += 1
        self._fit_table()

        notes = []
        if res.get("can_bits"):
            notes.append(f"Standard OBD-II answered on {res['can_bits']}-bit CAN.")
        if "obd_error" in res:
            notes.append("Standard OBD-II: " + res["obd_error"] + ".")
        for key, what in (("stored_error", "Stored codes"), ("pending_error", "Pending codes"),
                          ("permanent_error", "Permanent codes")):
            if key in res:
                notes.append(f"{what}: {res[key]}")
        if "volvo_error" in res:
            notes.append(f"Volvo code list (D2): {res['volvo_error']}")
        elif res.get("volvo") is not None:
            raw = " ".join(f"{b:02X}" for b in res["volvo"]["raw"])
            notes.append("Volvo code list (D2 AE 11) reply: " + (raw or "(empty: no codes)") +
                         "  (each 2 bytes is one code, shown the way VIDA does: ECM-XXXX)")
        head = (f"{n} code{'s' if n != 1 else ''} found." if n else "No codes stored. ")
        self._set(self._detail, head + ("\n\n" + "\n".join(notes) if notes else "")
                  + ("\n\nClick a code to see what it means." if n else ""))

        rd = res.get("readiness")
        if rd:
            self._mil.configure(text=("⚠  Check-engine light ON" if rd["mil"] else "✔  Check-engine light off"),
                                text_color=("#9a6700", "#e5a50a") if rd["mil"] else ("#2e7d32", "#4CAF50"))
            lines = [f"Codes the ECU reports: {rd['count']}", ""]
            unused = []
            for name, sup, ready in rd["monitors"]:
                if not sup:
                    unused.append(name)
                    continue
                lines.append(f"{name:<22}{'ready' if ready else 'NOT READY'}")
            if unused:
                lines += ["", "Not used on this engine:", "  " + ", ".join(unused)]
            lines += ["", "\"Not ready\" after clearing codes or a battery",
                      "disconnect is normal: drive normally for",
                      "a few days and they complete."]
            self._set(self._ready, "\n".join(lines))
        else:
            self._mil.configure(text="")
            self._set(self._ready, f"Couldn't read readiness: {res.get('readiness_error', 'no answer')}"
                      .replace(". The Volvo code list below doesn't need it", ""))

        fz = res.get("freeze")
        if fz and fz.get("code"):
            lines = [f"Saved when {fz['code']} set:", f"({obd.describe(fz['code'])[0]})", ""]
            for name, val, unit in fz["values"]:
                lines.append(f"{name:<30}{val} {unit}".rstrip())
            self._set(self._freeze, "\n".join(lines))
        elif fz is not None:
            self._set(self._freeze, "No freeze frame stored (no code has saved one).")
        else:
            why = res.get("freeze_error") or res.get("obd_error") or "no answer"
            self._set(self._freeze, "Couldn't read the freeze frame: "
                      + why.replace(". The Volvo code list below doesn't need it", ""))
        self.app._status(head.strip())

    def _show_detail(self):
        sel = self.tree.selection()
        if not sel or sel[0] not in self._rows:
            return
        code, kind = self._rows[sel[0]]
        if kind == "Volvo":
            self._set(self._detail, volvo_dtc.detail(code, self._p1_ecm))
            return
        title, desc, causes = obd.describe(code)
        what = {"Stored": "Stored: confirmed fault (it can turn the check-engine light on).",
                "Pending": "Pending: seen once; it becomes stored if it happens again on the next drive.",
                "Permanent": "Permanent: can't be cleared by a scan tool; the ECU removes it itself once the "
                             "fault has stayed fixed for a few drives."}[kind]
        text = f"{code}  {title}\n{what}\n\n{desc}"
        if causes:
            text += "\n\nCommon causes:\n" + "\n".join(f"  • {c}" for c in causes)
        self._set(self._detail, text)
