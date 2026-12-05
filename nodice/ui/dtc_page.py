"""DTC page: read and clear trouble codes, freeze frame and emissions readiness.

Standard OBD-II (nodice/obd.py) does the emissions side: stored, pending and
permanent codes with plain-English titles, the freeze frame, and the readiness
monitors. Volvo's own D2 code list (AE 11) is read too and shown as Volvo
code numbers, since there is no public text for those.
"""

import tkinter as tk
from tkinter import messagebox, ttk

import customtkinter as ctk

from .. import obd, operations
from . import theme
from .treeutil import enable_autosize

COLS = ("code", "kind", "title")
HDRS = ("Code", "Type", "Title")
WIDTHS = (90, 110, 560)


class DtcPage(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, corner_radius=12)
        self.app = app
        self._rows = {}        # iid -> (code, kind)
        ctk.CTkLabel(self, text="Trouble Codes (DTCs)", font=ctk.CTkFont(size=19, weight="bold")).pack(
            anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(self, text="Reads the engine ECU's fault codes, the freeze frame (the snapshot saved when a "
                                "code set) and the emissions readiness monitors. Ignition ON; reading changes nothing.",
                     text_color=("gray38", "gray60"), wraplength=950, justify="left").pack(anchor="w", padx=18)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(10, 4))
        ctk.CTkButton(top, text="\U0001f50d  Read codes", width=140, height=36,
                      command=self._read).pack(side="left")
        ctk.CTkButton(top, text="\U0001f9f9  Clear codes…", width=140, height=36, fg_color=theme.RED,
                      hover_color=theme.RED_HOVER, command=self._clear).pack(side="left", padx=10)
        self._mil = ctk.CTkLabel(top, text="", font=ctk.CTkFont(size=15, weight="bold"))
        self._mil.pack(side="left", padx=14)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=4)
        left = ctk.CTkFrame(body, corner_radius=8)
        left.pack(side="left", fill="both", expand=True)
        self.tree = ttk.Treeview(left, columns=COLS, show="headings", selectmode="browse",
                                 style="Volvo.Treeview", height=10)
        for col, hdr, w in zip(COLS, HDRS, WIDTHS):
            self.tree.heading(col, text=hdr)
            self.tree.column(col, width=w, minwidth=40, stretch=(col == "title"), anchor="w")
        self.tree.pack(fill="both", expand=True, padx=4, pady=4)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._show_detail())
        enable_autosize(self.tree)
        self._detail = ctk.CTkTextbox(left, height=150, wrap="word", font=ctk.CTkFont(size=13))
        self._detail.pack(fill="x", padx=4, pady=(0, 4))

        right = ctk.CTkFrame(body, corner_radius=8, width=360)
        right.pack(side="left", fill="y", padx=(8, 0))
        ctk.CTkLabel(right, text="Emissions readiness", font=ctk.CTkFont(size=14, weight="bold")).pack(
            anchor="w", padx=10, pady=(8, 2))
        self._ready = ctk.CTkTextbox(right, width=340, height=230, wrap="word", font=ctk.CTkFont(family="Consolas", size=12))
        self._ready.pack(fill="x", padx=8)
        ctk.CTkLabel(right, text="Freeze frame", font=ctk.CTkFont(size=14, weight="bold")).pack(
            anchor="w", padx=10, pady=(10, 2))
        self._freeze = ctk.CTkTextbox(right, width=340, height=260, wrap="word", font=ctk.CTkFont(family="Consolas", size=12))
        self._freeze.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self._set(self._detail, "Press Read codes. Click a code to see what it means and what usually causes it.")

    # -- helpers ------------------------------------------------------------------
    @staticmethod
    def _set(box, text):
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    # -- actions ------------------------------------------------------------------
    def _read(self):
        app = self.app
        device, pins = app.selected_device(), app.selected_pins()

        def work():
            res = obd.read_all(device, pins, app._cb_status())
            try:
                res["volvo"] = operations.read_volvo_dtcs(device, pins, app._cb_status())
            except Exception as exc:  # noqa: BLE001 - shown, the rest still counts
                res["volvo_error"] = str(exc)
            app._post("dtc_result", res)
        app._run(work, log="dtc")

    def _clear(self):
        if not messagebox.askyesno(
                "Clear the codes?", parent=self.app,
                message="This clears the engine ECU's stored codes, the freeze frame and the check-engine light.\n\n"
                        "It also resets the emissions readiness monitors to \"not ready\": they need a few drive "
                        "cycles to complete again, so don't clear right before an emissions test.\n\n"
                        "Ignition ON, engine OFF. Clear now?"):
            return
        app = self.app
        device, pins = app.selected_device(), app.selected_pins()

        def work():
            out = {}
            try:
                obd.clear_codes(device, pins, app._cb_status())
                out["obd"] = True
            except Exception as exc:  # noqa: BLE001
                out["obd_error"] = str(exc)
            try:
                operations.clear_volvo_dtcs(device, pins, app._cb_status())
                out["volvo"] = True
            except Exception as exc:  # noqa: BLE001
                out["volvo_error"] = str(exc)
            app._post("dtc_cleared", out)
        app._run(work, log="dtc")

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
        parts.append("Volvo code list cleared." if out.get("volvo")
                     else f"Volvo clear (D2) failed: {out.get('volvo_error')}")
        self._set(self._detail, "\n".join(parts) + "\n\nPress Read codes to check.")
        self.app._status(" ".join(parts))

    def show(self, res):
        self.tree.delete(*self.tree.get_children())
        self._rows.clear()
        n = 0
        for key, kind in (("stored", "Stored"), ("pending", "Pending"), ("permanent", "Permanent")):
            for code in res.get(key, []):
                title = obd.describe(code)[0]
                iid = self.tree.insert("", "end", values=(code, kind, title))
                self._rows[iid] = (code, kind)
                n += 1
        volvo = (res.get("volvo") or {}).get("codes", [])
        for code in volvo:
            iid = self.tree.insert("", "end", values=(code, "Volvo (D2)", "Volvo code: no public description"))
            self._rows[iid] = (code, "Volvo")
            n += 1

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
            self._set(self._detail, f"{code} (Volvo D2 code)\n\nVolvo's own code number from the engine ECU. "
                                    "Volvo's descriptions for these come from VIDA and aren't public, so NoDiCE "
                                    "can't name it. The same fault usually also shows as a standard P-code above.")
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
