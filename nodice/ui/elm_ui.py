"""ELM327-type adapters in the app (Veepeak, OBDLink, vLinker and the like).

The Bluetooth ones are in the same list as the WiCAN, the USB ones in the wired
list. Everything runs the same code as with a J2534 adapter: elm_j2534.py stands in for the driver. The only
difference is that each one is tested first ("Test connection", elm_test.py),
and that NoDiCE then allows what it proved to be good for: logging, reading
too, or flashing too.

A mixin for NoDiceApp, used by wireless.py.
"""

import dataclasses

from .. import elm_test, fastloader, vbatt
from ..elm_link import ElmAdapter
from ..j2534 import shared
from ..j2534.errors import J2534Error
from ..platforms import registry as platforms
from . import dialogs as messagebox
from . import theme

WHAT = {"log": "Talking to the car", "read": "Reading the ECU", "flash": "Flashing"}


class ElmMixin:

    def selected_elm(self):
        """The picked adapter if it's one of these, else None."""
        adapter = self.selected_device()
        return adapter if isinstance(adapter, ElmAdapter) else None

    def _elm_result(self, adapter):
        return (self.settings.get("elm_tests") or {}).get(adapter.key)

    def _elm_with_result(self, adapter):
        """The adapter with what its test said about how to talk to it."""
        result = self._elm_result(adapter) or {}
        return dataclasses.replace(adapter, count_answers=bool(result.get("count")), body_bus=bool(result.get("body")))

    def _keep_elm_result(self, adapter, result):
        self._remember("elm_tests", dict(self.settings.get("elm_tests") or {}, **{adapter.key: result}))
        self._show_elm_result()

    def _show_elm_result(self):
        """The line under the adapter: what it may be used for."""
        adapter = self.selected_elm()
        self._elm_line.pack_forget()
        if adapter is not None:
            result = self._elm_result(adapter)
            good = elm_test.level(result) in elm_test.LEVELS
            self._elm_line.configure(text=elm_test.describe(result), text_color=theme.MUTED if good else theme.AMBER)
            self._elm_line.pack(anchor="w", padx=14, pady=(2, 0), before=self._adapter_btns)

    # -- what may it do? ----------------------------------------------------------
    def _elm_allows(self, need):
        """May the picked adapter do this ("log" | "read" | "flash")? Says why not.
        Always True for a J2534 adapter and the WiCAN."""
        adapter = self.selected_elm()
        if adapter is None:
            return True
        result = self._elm_result(adapter)
        if elm_test.level(result) is None:
            if messagebox.askyesno("Test this adapter first", parent=self, message=(
                    f"Adapters of this kind differ a lot, so NoDiCE first finds out what {adapter.title} can safely do: "
                    "logging, reading or flashing.\n\nThe test only asks the engine ECU for data and changes nothing. "
                    "Turn the ignition on, engine off.\n\nTest it now?")):
                self._show("connection")
                self._elm_test()
            else:
                self._status("Not started: this adapter hasn't been tested yet (Connection page → Test connection).")
            return False
        if need != "log" and platforms.protocol(self.selected_platform()) != "d2":
            why = ["NoDiCE can only measure what reading and flashing need on a P1 so far"]
        elif elm_test.allows(result, need):
            return True
        else:
            why = result.get("why") or ["The test didn't get that far"]
        messagebox.showinfo(f"{WHAT[need]} is off for this adapter", parent=self, message=(
            f"{adapter.title} can't do this safely:\n\n  • " + "\n  • ".join(why)
            + "\n\nUse a J2534 adapter or a WiCAN Pro for this. If you think the test was unlucky, press "
              "Test connection on the Connection page to run it again."))
        self._status(f"Not started: {WHAT[need][0].lower()}{WHAT[need][1:]} is off for this adapter.")
        return False

    def _elm_flash_ok(self):
        """Before a flash: what these adapters can't do in any case."""
        if self.selected_elm() is None:
            return True
        if self.tcu_picked():
            text = ("The gearbox computer (TCU) is flashed through its own bootloader, which NoDiCE's fast loader "
                    "can't stand in for. The test of this adapter only measured what the fast loader needs.\n\nUse a "
                    "J2534 adapter or a WiCAN Pro to flash the TCU.")
        elif not self._fast_loader():
            text = ("Volvo's loader tells NoDiCE to wait while it's still sending. An adapter of this kind "
                    "can't listen while it sends, so it would miss that.\n\nSet Loader to \"NoDiCE fast\" to flash "
                    "with this adapter: that one checks every block and waits for the answer.")
        elif self.allow_boot_var.get():
            text = ("This flash runs from this PC. If the connection drops while the boot area is being written, the ECU "
                    "has to be opened and fixed on the bench.\n\nUntick \"Allow boot area writes\", or use a J2534 "
                    "adapter or a WiCAN Pro for the boot area.")
        else:
            return True
        messagebox.showinfo("Not with this adapter", parent=self, message=text)
        self._status("Flash not started -- see the message.")
        return False

    # -- jobs -------------------------------------------------------------------------
    def _through_elm(self, fn, log, kind, ask=True):
        """Run a wired adapter's job `fn`, on one connection from start to end."""
        adapter = self.selected_elm()

        def again(**_kw):
            self._through_elm(fn, log, kind, ask=False)

        def job():
            self._post("status", f"Connecting to {adapter.label}")
            lib = shared.acquire(adapter)
            try:
                if ask and kind in ("read", "flash"):
                    try:
                        volts = lib.read_vbatt()
                    except J2534Error:
                        volts = None
                    if volts is not None and volts < vbatt.LOW:
                        self._post("status", f"The battery is at {volts:.1f} V.")
                        self._post("wireless_ask", ("battery", (kind, volts), again))
                        return
                fn()
            except fastloader.TooFast as exc:
                self._post("elm_tested", (adapter, elm_test.lower(self._elm_result(adapter), "log", str(exc))))
                raise
            finally:
                shared.release(lib)
        return self._run(job, log=log, wireless=True, kind=kind)

    def _elm_test(self):
        """Connection page, Test connection: find out what this adapter is good for."""
        adapter, platform, pins = self.selected_elm(), self.selected_platform(), self.selected_pins()
        if not self._platform_ok():
            return

        def out(text):
            self._post("log", ("conn", text))

        def work():
            try:
                result = elm_test.run(adapter, platform, pins, self._cb_status(), self.stop_flag.is_set)
            except elm_test.Stopped:
                self._post("status", "Test stopped. Nothing was changed."); return
            out("  ---------------- What this adapter can do ----------------")
            for line in elm_test.report(result):
                out(line)
            self._post("elm_tested", (adapter, result))
            self._post("status", elm_test.describe(result))
        if self._run(work, log="conn", wireless=True):
            self._log(self.conn_log, f"Testing {adapter.label} on the car. It only asks the engine ECU for data ...")

    def _elm_detect(self):
        """Connection page, Detect adapter: open it and say what it is."""
        adapter = self.selected_elm()

        def work():
            self._post("status", f"Connecting to {adapter.label}")
            lib = shared.acquire(adapter)
            try:
                self._post("log", ("conn", "  Opened OK."))
                self._post("log", ("conn", f"    device:    {lib.bus.chip}"))
                if lib.bus.volts is not None:
                    self._post("log", ("conn", f"    battery:   {lib.bus.volts:.1f} V"))
            finally:
                shared.release(lib)
            self._post("log", ("conn", f"  {elm_test.describe(self._elm_result(adapter))}"))
            self._post("status", "Adapter opened.")
        if self._run(work, log="conn", car=False, wireless=True):
            self._log(self.conn_log, f"Opening {adapter.label} ...")

    # -- texts ---------------------------------------------------------------------------
    def _elm_read_time(self, nbytes, fast):
        minutes = elm_test.read_minutes(self._elm_result(self.selected_elm()), nbytes, fast)
        took = f"{minutes} minutes" if minutes < 90 else f"{minutes / 60:.1f} hours"
        return (f"With this adapter the read should take about {took}. That's worked out from its test, and nobody "
                "has done one yet." + ("" if fast or minutes < 60 else
                                       " The NoDiCE fast loader is much quicker: see Loader on the Flasher page."))
