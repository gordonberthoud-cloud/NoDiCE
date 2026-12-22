"""Add / edit a logging parameter -- a small customtkinter dialog."""

import customtkinter as ctk

from .icon import apply_popup_icon
from . import placement

from ..logging_params import LogParameter


_FIELDS = [
    ("name", "Name", str),
    ("addr", "Address (hex)", "hex"),
    ("size", "Size (bytes)", int),
    ("unit", "Unit", str),
    ("factor", "Factor", float),
    ("offset", "Offset", float),
    ("bitmask", "Bitmask (hex)", "hex"),
    ("description", "Comment", str),
]


class ParamDialog(ctk.CTkToplevel):
    """Modal-ish editor. Call .show() to get a LogParameter back, or None."""

    def __init__(self, parent, param=None, title="Add Parameter"):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title(title)
        self.geometry("420x560")
        self.result = None
        self._param = param
        self._entries = {}

        src = param or LogParameter(name="", addr=0)
        row = 0
        for key, label, kind in _FIELDS:
            ctk.CTkLabel(self, text=label).grid(row=row, column=0, sticky="w", padx=12, pady=6)
            entry = ctk.CTkEntry(self, width=240)
            value = getattr(src, key)
            if kind == "hex":
                entry.insert(0, f"0x{value:X}")
            else:
                entry.insert(0, str(value))
            entry.grid(row=row, column=1, padx=12, pady=6)
            self._entries[key] = (entry, kind)
            row += 1

        # "Show as": the unit the Logger shows and logs this label in.
        ctk.CTkLabel(self, text="Show as").grid(row=row, column=0, sticky="w", padx=12, pady=6)
        self._show_var = ctk.StringVar()
        self._show_menu = ctk.CTkOptionMenu(self, variable=self._show_var, values=["-"], width=240)
        self._show_menu.grid(row=row, column=1, padx=12, pady=6); row += 1
        self._show_opts = []
        self._refresh_show_as(src.display_unit)
        for key in ("unit", "name"):
            self._entries[key][0].bind("<KeyRelease>", lambda _e: self._refresh_show_as(), add="+")

        self._float_var = ctk.BooleanVar(value=(src.data_type == "float"))
        ctk.CTkCheckBox(self, text="IEEE float value", variable=self._float_var).grid(
            row=row, column=1, sticky="w", padx=12, pady=4); row += 1
        self._signed_var = ctk.BooleanVar(value=src.is_signed)
        ctk.CTkCheckBox(self, text="Signed", variable=self._signed_var).grid(
            row=row, column=1, sticky="w", padx=12, pady=4); row += 1
        self._inverse_var = ctk.BooleanVar(value=src.is_inverse)
        ctk.CTkCheckBox(self, text="Inverse conversion (factor / (value+offset))",
                        variable=self._inverse_var).grid(row=row, column=1, sticky="w", padx=12, pady=4); row += 1

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.grid(row=row, column=0, columnspan=2, pady=16)
        ctk.CTkButton(btns, text="OK", width=90, command=self._ok).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Cancel", width=90, fg_color=("gray55", "gray40"),
                      command=self.destroy).pack(side="left", padx=6)

    def _refresh_show_as(self, keep=None):
        """Fill the Show-as list from the Unit (and Name: lambda) typed in."""
        from ..units import targets
        if keep is None:
            keep = self._picked_unit()
        unit = self._entries["unit"][0].get()
        name = self._entries["name"][0].get()
        opts = targets(unit, name)
        self._show_opts = opts
        if not opts:
            labels = [f"{unit.strip() or 'no unit'} (nothing to convert to)"]
            self._show_menu.configure(values=labels, state="disabled")
            self._show_var.set(labels[0])
            return
        labels = [f"{opts[0]} (A2L unit)"] + opts[1:]
        self._show_menu.configure(values=labels, state="normal")
        self._show_var.set(keep if keep in opts[1:] else labels[0])

    def _picked_unit(self):
        """"" for the label's own unit, else the picked display unit."""
        v = self._show_var.get() if hasattr(self, "_show_var") else ""
        return v if v in self._show_opts[1:] else ""

    def _ok(self):
        try:
            vals = {}
            for key, (entry, kind) in self._entries.items():
                text = entry.get().strip()
                if kind == "hex":
                    vals[key] = int(text, 16) if text.lower().startswith("0x") else int(text or "0", 16)
                elif kind == int:
                    vals[key] = int(float(text or "0"))
                elif kind == float:
                    vals[key] = float(text or "0")
                else:
                    vals[key] = text
        except ValueError:
            ctk.CTkLabel(self, text="Check the number fields.", text_color=("#c0392b", "#e06c75")).grid(
                row=99, column=0, columnspan=2)
            return
        self.result = LogParameter(
            name=vals["name"], addr=vals["addr"], size=max(1, vals["size"]),
            data_type="float" if self._float_var.get() else "int",
            bitmask=vals["bitmask"], unit=vals["unit"],
            is_signed=self._signed_var.get(), is_inverse=self._inverse_var.get(),
            factor=vals["factor"], offset=vals["offset"],
            description=vals["description"],
            enabled=(self._param.enabled if self._param else True),
            source_addr=self._param.source_addr if self._param else None,
            match=self._param.match if self._param else "",
            display_unit=self._picked_unit(),
            kind=self._param.kind if self._param else "mem",    # a Haldex channel stays one
        )
        if self._param:
            # Remember which A2L-defined properties you changed: the A2L check
            # on load never overrides those (everything else follows the A2L).
            from ..logging_params import A2L_FIELDS
            changed = {f for f in A2L_FIELDS if getattr(self.result, f) != getattr(self._param, f)}
            self.result.edited = frozenset(self._param.edited) | changed
        if self._param and vals["addr"] != self._param.addr and self._param.source_addr is not None:
            self.result.match = "edited"     # address typed over the A2L / ported one
        if self.result.source_addr is None:
            self.result.match = "manual"     # typed in by hand: used as-is, never cross-referenced
        self.destroy()

    def show(self):
        placement.place(self, self.master, "param")
        self.grab_set()
        self.wait_window()
        return self.result
