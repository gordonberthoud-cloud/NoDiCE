"""Battery voltage popup: a live meter with good / okay / bad ranges.

Opened three ways:
    INFO      clicking the voltage in the sidebar (any time)
    PRESTART  starting a Read or Flash while the battery is below 11.2 V
    DURING    the battery drops below 11.2 V while a Read or Flash runs

The main button changes with the voltage: "Ignore -RISKY" while it's below
the threshold, "Close" once it's back above. During a Read/Flash there is
also Pause / Resume (stops between write blocks; the bootloader waits).
"""

import tkinter as tk

import customtkinter as ctk

from .. import vbatt
from . import theme
from .icon import apply_popup_icon

INFO, PRESTART, DURING = "info", "prestart", "during"

ZONE_COLORS = {"bad": "#c0392b", "okay": "#e5a50a", "good": "#27ae60", None: "gray55"}
METER_W, METER_H = 460, 64
PAD = 14


def fmt(volts):
    return "--" if volts is None else f"{volts:.1f} V"


class VoltageDialog(ctk.CTkToplevel):
    """Non-modal for INFO/DURING; PRESTART is modal and .result says what to do
    (True = start the job, False = don't)."""

    def __init__(self, parent, mode=INFO, job="flash", volts=None, can_pause=False,
                 on_ignore=None, on_pause=None, on_close=None):
        super().__init__(parent)
        apply_popup_icon(self)
        self.title("Battery voltage")
        self.resizable(False, False)
        self.mode, self.job = mode, job
        self.result = False
        self._on_ignore, self._on_pause, self._on_close = on_ignore, on_pause, on_close
        self._volts = volts
        self._paused = False
        self._can_pause = False

        self._head = ctk.CTkLabel(self, text="", font=ctk.CTkFont(size=17, weight="bold"))
        self._head.pack(anchor="w", padx=20, pady=(16, 2))
        self._value = ctk.CTkLabel(self, text=fmt(volts), font=ctk.CTkFont(size=34, weight="bold"))
        self._value.pack(anchor="w", padx=20)
        self._desc = ctk.CTkLabel(self, text="", text_color=("gray30", "gray70"), font=ctk.CTkFont(size=13))
        self._desc.pack(anchor="w", padx=20)

        self._canvas = tk.Canvas(self, width=METER_W, height=METER_H, highlightthickness=0, bg=theme.pal()["canvas"])
        self._canvas.pack(padx=20, pady=(10, 4))

        self._msg = ctk.CTkLabel(self, text="", wraplength=METER_W, justify="left", font=ctk.CTkFont(size=13))
        self._msg.pack(anchor="w", padx=20, pady=(6, 0))

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=16)
        self._main = ctk.CTkButton(btns, text="Close", width=160, command=self._main_pressed)
        self._main.pack(side="right")
        self._pause_btn = ctk.CTkButton(btns, text="⏸  Pause", width=130, fg_color=theme.GREY,
                                        command=self._pause_pressed)
        if mode == PRESTART:
            ctk.CTkButton(btns, text="Cancel", width=110, fg_color=theme.GREY,
                          command=self._cancel).pack(side="left")
        self.set_can_pause(can_pause)
        self.protocol("WM_DELETE_WINDOW", self._x_pressed)
        self.update_voltage(volts)
        self.after(10, lambda: self._center_on(parent))

    def _center_on(self, parent):
        try:
            self.update_idletasks()
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
            self.lift()
        except tk.TclError:
            pass

    # -- live updates ----------------------------------------------------------
    def update_voltage(self, volts):
        self._volts = volts
        z = vbatt.zone(volts)
        self._value.configure(text=fmt(volts), text_color=ZONE_COLORS[z])
        self._desc.configure(text=vbatt.describe(volts))
        self._draw_meter(volts)
        low = self.is_low()
        if low:
            self._main.configure(text="Ignore -RISKY", fg_color=theme.RED, hover_color=theme.RED_HOVER)
        else:
            self._main.configure(text="Close", fg_color=theme.BLUE, hover_color=theme.BLUE_HOVER)
        self._head.configure(text=self._heading(low))
        self._msg.configure(text=self._message(low))

    def is_low(self):
        """Below the threshold (no reading counts as low only when we were warned)."""
        if self._volts is None:
            return self.mode != INFO
        return self._volts < vbatt.LOW

    def set_mode(self, mode):
        self.mode = mode
        self.update_voltage(self._volts)

    def set_can_pause(self, can_pause):
        self._can_pause = bool(can_pause)
        if can_pause:
            self._pause_btn.pack(side="left", padx=(8, 0))
        else:
            self._pause_btn.pack_forget()

    def set_paused(self, paused):
        self._paused = paused
        self._pause_btn.configure(text="▶  Resume" if paused else "⏸  Pause",
                                  fg_color=theme.GREEN if paused else theme.GREY,
                                  hover_color=theme.GREEN_HOVER if paused else ("gray30", "gray30"))
        self._msg.configure(text=self._message(self.is_low()))

    # -- text ----------------------------------------------------------------------
    def _heading(self, low):
        if self.mode == INFO or not low:
            return "\U0001f50b  Battery voltage"
        return "⚠  Battery voltage is low"

    def _message(self, low):
        th = f"{vbatt.LOW:.1f} V"
        what = "flash" if self.job == "flash" else "read"
        if self._paused:
            return (f"The {what} is paused, and the ECU is waiting. Connect a charger, a jump pack, or another "
                    "car with its engine running, then press Resume. Keep the ignition on.")
        if self.mode == PRESTART:
            if low:
                return (f"The battery is below {th}. Connect a battery charger before you start the {what}. "
                        f"If the voltage drops too far part-way, the {what} fails"
                        + (" and the ECU won't start until a flash finishes." if what == "flash" else ".")
                        + f"\n\nIgnore -RISKY starts the {what} anyway.")
            return f"The voltage is back above {th}. Close starts the {what}."
        if self.mode == DURING:
            if low:
                return (f"The battery dropped below {th} during the {what}. Connect a battery charger now. "
                        "If you have none, switch off lights, the blower and heated seats, and don't crank "
                        "the engine. Finishing is usually better than waiting."
                        + ("\n\nPause stops after the current block and lets the ECU wait while you fetch power."
                           if self._can_pause else ""))
            return f"The voltage is back above {th}."
        return (f"Read by the adapter from the OBD port. Below {th} NoDiCE suggests a charger before a "
                "read or flash, and warns you if it drops that low during one.")

    # -- meter ---------------------------------------------------------------------
    def _x(self, volts):
        lo, hi = vbatt.SCALE_MIN, vbatt.SCALE_MAX
        v = min(max(volts, lo), hi)
        return PAD + (METER_W - 2 * PAD) * (v - lo) / (hi - lo)

    def _draw_meter(self, volts):
        c = self._canvas
        c.delete("all")
        p = theme.pal()
        c.configure(bg=p["canvas"])
        top, bar_h = 14, 18
        bands = [(vbatt.SCALE_MIN, vbatt.LOW, "bad"), (vbatt.LOW, vbatt.GOOD, "okay"),
                 (vbatt.GOOD, vbatt.HIGH_OK, "good"), (vbatt.HIGH_OK, vbatt.HIGH_BAD, "okay"),
                 (vbatt.HIGH_BAD, vbatt.SCALE_MAX, "bad")]
        for lo, hi, z in bands:
            c.create_rectangle(self._x(lo), top, self._x(hi), top + bar_h, fill=ZONE_COLORS[z], width=0)
        for v in range(int(vbatt.SCALE_MIN), int(vbatt.SCALE_MAX) + 1):
            x = self._x(v)
            c.create_line(x, top + bar_h, x, top + bar_h + 4, fill=p["tick"])
            c.create_text(x, top + bar_h + 13, text=str(v), fill=p["ticktext"], font=("Segoe UI", 9))
        x = self._x(vbatt.LOW)
        c.create_line(x, top - 4, x, top + bar_h + 2, fill="white", dash=(3, 2))
        if volts is not None:
            x = self._x(volts)
            c.create_polygon(x - 7, 2, x + 7, 2, x, top + 2, fill="white", outline="black")
            c.create_line(x, top, x, top + bar_h, fill="white", width=3)

    # -- buttons -------------------------------------------------------------------
    def _main_pressed(self):
        low = self.is_low()
        if self.mode == PRESTART:
            self.result = True
            self.destroy()
            return
        if self.mode == DURING and low and self._on_ignore:
            self._on_ignore()
        self._finish()

    def _pause_pressed(self):
        if self._on_pause:
            self._on_pause(not self._paused)

    def _cancel(self):
        self.result = False
        self.destroy()

    def _x_pressed(self):
        if self.mode == PRESTART:
            self._cancel()
        else:
            self._main_pressed()

    def _finish(self):
        if self._on_close:
            self._on_close()
        self.destroy()

    def show_modal(self):
        self.grab_set()
        self.wait_window()
        return self.result
