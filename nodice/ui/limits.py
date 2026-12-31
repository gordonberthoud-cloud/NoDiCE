"""What the picked adapter can't do: those buttons are grey, and say why when
you point at them.

Only what was measured (elm_test.py) or what an adapter lacks counts, never its
kind. A slow one isn't stopped: it gets a warning (`_slow_flash_ok`). One that
hasn't been tested keeps its buttons: pressing one offers the test.

A mixin for NoDiceApp. `_gate(widget, need)` registers a button; `need` is one of
WHAT's words, or a function that returns one.
"""

from .. import elm_test, operations
from ..platforms import p1
from ..platforms import registry as platforms
from . import dialogs as messagebox
from . import theme
from .tooltip import Tooltip

WHAT = {"log": "Talking to the car", "read": "Reading the ECU", "flash": "Flashing",
        "body": "The dash and other body modules", "boot": "Writing the boot area"}

DROPS = ("If the connection drops while the boot area is being written, the ECU has to be opened and fixed on the "
         "bench. So over Wireless this needs an adapter that keeps the file and finishes the flash by itself, like the "
         "WiCAN Pro does for the P1 engine ECU. Here this PC sends every byte.")

CAN_ONLY = ("This kind of adapter only does CAN here. A Volvo with a 250k network (older P2, and P80) also needs a K-line, "
            "so use a wired J2534 adapter that has one (Connection page → Advanced → Check K-line).")

CATCH_SENDS = 100       # messages a second that surely put one in the ECU's 20 ms after power-up


class LimitsMixin:

    def _gate(self, widget, need):
        self._gates.append((widget, need, Tooltip(widget, "")))

    def _gates_soon(self):
        """Something they depend on has changed."""
        if self._gates_due is None:
            self._gates_due = self.after_idle(self._refresh_gates)

    def _refresh_gates(self):
        self._gates_due = None
        known = {}
        for widget, need, tip in self._gates:
            need = need() if callable(need) else need
            if need not in known:
                known[need] = self._why_not(need)
            why, was = known[need], bool(tip.text)
            if why and not was and self._holds_adapter(widget):
                continue                              # it says Disconnect now
            tip.text = why
            if why and widget is self._boot_box:
                self.allow_boot_var.set(False)
            if bool(why) != was:
                widget.configure(state="disabled" if why else "normal")
                if why:
                    tip.color = widget.cget("fg_color")
                widget.configure(fg_color=theme.OFF_BUTTON if why else tip.color)

    def _holds_adapter(self, widget):
        return (widget is self._connect_btn and self._connected
                or widget is self.canbus._conn_btn and self.canbus.connected)

    # -- the K-line of 250k Volvos ----------------------------------------------------
    def _needs_kline(self):
        """The same rule as operations.D2Connection: every D2 connection at 250k."""
        return (platforms.protocol(self.selected_platform()) == "d2"
                and self.selected_baud() == operations.kline_bridge.BAUDRATE)

    def _can_only(self):
        return self.wireless_on or self.selected_elm() is not None

    def _kline_first(self, fn, log):
        """The job `fn`, with the adapter's K-line checked before it when this car needs one."""
        if not self._needs_kline():
            return fn
        device = self.selected_device()

        def job():
            self._post("status", "Checking the adapter's K-line...")
            ok, text = operations.check_kline(device)
            if not ok:
                raise RuntimeError("Not started, and nothing was sent to the car. " + text)
            self._post("log", (log, "  " + text))
            fn()
        return job

    def _on_kline(self):
        """Connection page, Advanced: does this adapter have a K-line?"""
        device = self.selected_device()
        if device is None:
            self._status("No adapter selected."); return
        if self._can_only():
            self._log(self.conn_log, "K-line check: " + CAN_ONLY)
            self._status("No K-line over this adapter."); return

        def work():
            ok, text = operations.check_kline(device)
            self._post("log", ("conn", "  " + text))
            self._post("status", "The adapter offers a K-line." if ok else "The K-line didn't open. See Messages.")
        if self._run(work, log="conn", car=False):
            self._log(self.conn_log, f"Checking the K-line of {device.name} (nothing is sent) ...")

    # -- the reasons ------------------------------------------------------------------
    def _why_not(self, need):
        """Why the picked adapter can't do this, or "". (Nothing is known about one that wasn't tested.)"""
        if need == "boot":
            return DROPS if self.wireless_on and not self.wican_does_it() else ""
        adapter = self.selected_elm()
        if self._needs_kline() and self._can_only():
            return CAN_ONLY
        why = self._elm_why_not(adapter, need) if adapter is not None else ""
        if not why and need == "flash":
            why = self._file_why_not()
        return why

    def _elm_untested(self, adapter, need):
        result = self._elm_result(adapter)
        return elm_test.level(result) is None or need != "log" and not elm_test.fits(result, self.selected_platform())

    def _elm_why_not(self, adapter, need):
        if self._elm_untested(adapter, need):
            return ""
        result, title = self._elm_result(adapter), adapter.title
        again = " Test connection on the Connection page measures it again."
        fast = need == "flash" and self._fast_loader()       # it notices a loss and sends that piece again
        if not elm_test.allows(result, "log" if need == "body" else "read" if fast else need):
            whys = [w.removeprefix("Flashing: " if need == "flash" else "Reading: ")
                    for w in result.get("why") or ["The test didn't get that far"]]
            whys = [w[0].upper() + w[1:] for w in whys]
            why = f"{WHAT[need]} is off for {title}. " + ". ".join(whys) + "."
            if elm_test.allows(result, "read"):
                why += " One lost message spoils a whole flash, and then the car doesn't start until it's done again."
                if self._fast_can_do_it():
                    why += " With Loader set to \"NoDiCE fast\" it can flash: that one sends a lost piece again."
            return why + again
        if need == "body" and not result.get("body"):
            return (f"{WHAT[need]} are off for {title}. " + (
                "The dash didn't answer through it in its test." + again if "body" in result else
                "It only reaches the engine bus (pins 6 + 14), not the body bus on 3 + 11."))
        return ""

    def _fast_can_do_it(self):
        return (self.selected_platform() == platforms.DEFAULT and self.selected_ecu() == p1.ECM_ADDRESS
                and not self.tcu_picked())

    def _slow_flash_ok(self, nbytes):
        """Before a flash with a slow adapter: say strongly that a faster one is better. The user decides."""
        adapter = self.selected_elm()
        if adapter is None:
            return True
        result, known = self._elm_result(adapter), self._fast_can_do_it()       # (the P1 engine ECU)
        way = "fast" if self._fast_loader() or platforms.protocol(self.selected_platform()) != "d2" else "listen"
        if not elm_test.slow(result, nbytes, way):
            return True
        speed = result.get(elm_test.WAYS[way][0]) or 0
        text = (f"{adapter.title} sent {speed:.0f} messages a second in its test. At that speed this flash "
                f"should take about {elm_test.time_text(elm_test.flash_minutes(result, nbytes, way))}."
                + (" A MongoosePro does it in under 5 minutes." if known else "")
                + "\n\nWe strongly recommend a faster adapter. Until the flash has finished, the car won't run, and "
                "all that time the battery, the connection, this PC and the ignition have to hold out. If one of "
                "them doesn't, the flash has to be done again before the car starts.\n\n"
                + ("The ECU's loader waits as long as it takes, so slow by itself does no harm. That comes from "
                   "reading its code: nobody has tried a flash this slow." if known else
                   "Nobody knows whether this control unit gives up when it's fed this slowly. That was never tested.")
                + "\n\nIf you go on: battery charger on, laptop on its own charger, and don't touch the adapter "
                "or the key.")
        if messagebox.askaction("Very slow adapter for a flash", parent=self, message=text, action="Flash anyway",
                                kind="danger"):
            return True
        self._status("Flash cancelled: this adapter is slow. A faster one is strongly recommended.")
        return False

    def _catch_speed(self):
        """For the Wait for power-up popup: is the adapter quick enough? It writes nothing, so
        a slow one may try. (Not tested yet is fine too: the test needs an ECU that answers.)"""
        adapter = self.selected_elm()
        if adapter is None:
            return ""
        speed = (self._elm_result(adapter) or {}).get("sends") or 0
        if speed >= CATCH_SENDS:
            return ""
        return ((f"{adapter.title} sent {speed:.0f} messages a second in its test" if speed else
                 f"NoDiCE doesn't know how fast {adapter.title} is")
                + ", and the ECU only listens for about 20 ms after its power comes on. So it may take many tries. A "
                  "J2534 adapter or a WiCAN Pro is much more likely to catch it.\n\n")

    def _file_why_not(self):
        """Does the file on the Flash card have a boot area that would be written too?"""
        if not self.wireless_on or self._fast_loader() or self.tcu_picked():
            return ""                                  # (the fast loader has its tick box, the TCU's is never written)
        path = self.flash_fw.get().strip()
        try:
            plan = path and operations.flash_plan(self.selected_ecu(), path, int(self.flash_base.get(), 0),
                                                  self.flash_sbl.get().strip() or None, self._flash_start(),
                                                  self.selected_platform())
        except (ValueError, OSError):
            return ""                                  # Flash says what's wrong with it
        return self._plan_why_not(plan) if plan else ""

    def _plan_why_not(self, plan):
        if not self.wireless_on or self.tcu_picked() or self.wican_does_it() and plan["me9"]:
            return ""
        part = operations.boot_area_in(self.selected_platform(), self.selected_ecu(), plan["regions"])
        if part is None:
            return ""
        return (f"This file would also write 0x{part[0]:X}-0x{part[1] - 1:X}, where the boot area is or may be. "
                + DROPS + " Use a file without that part, or a cable.")

    # -- pressed anyway (a menu, or before the first test) --------------------------------
    def _adapter_allows(self, need):
        """May the picked adapter do this? Says why not, or offers to test it."""
        if self._needs_kline() and self._can_only():
            return self._say_why_not(need, CAN_ONLY)
        adapter = self.selected_elm()
        if adapter is not None and self._elm_untested(adapter, need):
            if messagebox.askyesno("Test this adapter first", parent=self, message=(
                    f"Adapters of this kind differ a lot, so NoDiCE first finds out what {adapter.title} can safely "
                    "do: logging, reading or flashing. That's measured for each kind of car.\n\nThe test only asks the "
                    "engine ECU for data and changes nothing. Turn the ignition on, engine off.\n\nTest it now?")):
                self._show("connection")
                self._elm_test()
            else:
                self._status("Not started: this adapter hasn't been tested on this kind of car yet "
                             "(Connection page → Test connection).")
            return False
        why = self._why_not(need)
        return not why or self._say_why_not(need, why)

    def _say_why_not(self, need, why):
        messagebox.showinfo("Not with this adapter", parent=self, message=why)
        self._status(f"Not started. {WHAT[need]}: not with this adapter.")
        return False
