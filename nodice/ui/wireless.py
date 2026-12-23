"""The wireless side of the app: the Connection page's Wired / Wireless choice.

Whatever works with a wired adapter works through a WiCAN Pro too (Gordon,
2026-12-22: never treat them as separate). Two ways:

* The WiCAN does it by itself: read, flash, compare and log the P1 engine ECU
  (`wican_does_it()`), and wake the buses. That goes on if the link drops.
* Everything else runs the same code as with a wired adapter, with the WiCAN as
  the J2534 adapter (wican_j2534.py): a WirelessAdapter stands in for the
  wired device. New features get this for free.

Other Bluetooth adapters (ELM327 type) are in the same list: see elm_ui.py.

A mixin for NoDiceApp.
"""

import os
import threading

import customtkinter as ctk

from .. import checksums, elm_link, elm_test, fast_ops, vbatt, wican, wican_j2534, wican_link, wican_log
from ..platforms import p1
from ..platforms import registry as platforms
from . import dialogs as messagebox
from .elm_ui import ElmMixin

WIRED, WIRELESS = "Wired", "Wireless"
FLASH, COMPARE = "flash", "compare"


class WirelessMixin(ElmMixin):

    # -- which connection? ----------------------------------------------------
    @property
    def wireless_on(self):
        return self.link_var.get() == WIRELESS

    def selected_wireless(self):
        for a in self.wireless:
            if a.label == self.wireless_var.get():
                return self._elm_with_result(a) if isinstance(a, elm_link.ElmAdapter) else a
        return None

    def wican_does_it(self):
        """Is this the ECU that the WiCAN reads, flashes and logs by itself?"""
        return (self.wireless_on and self.selected_elm() is None and self.selected_platform() == platforms.DEFAULT
                and self.selected_ecu() == wican.ECU_ADDR and self.selected_baud() == p1.BAUDRATE
                and self.selected_pins() in (p1.PINS_DEFAULT, p1.PINS_6_14))

    def _wican_speed(self):
        """The engine bus speed the WiCAN has to be set to, None = not used."""
        return None if self.selected_pins() == p1.PINS_3_11 else str(self.selected_baud() // 1000)

    def _load_wireless(self):
        """The adapters seen before, so one can be picked without searching."""
        saved = [elm_link.from_saved(d) for d in self.settings.get("wireless_seen")]
        self.wireless = [a for a in saved if a is not None]

    def _on_link_change(self, _value=None):
        if self.busy:
            self.link_var.set(WIRED if self.wireless_on else WIRELESS)
            self._status("Busy -- wait for the current action to finish."); return
        self._remember("link", self.link_var.get())
        self._apply_link()
        if self.wireless_on and not self.wireless:
            self._find_wireless()

    def _apply_link(self):
        """Show what fits the picked connection, on both pages."""
        on = self.wireless_on
        for show, w in ((not on, self._dev_om), (on, self._wl_om)):
            w.grid() if show else w.grid_remove()
        self._refresh_btn.configure(text="Search" if on else "Refresh",
                                    command=self._find_wireless if on else self._refresh_devices)
        self._show_wireless_list()
        self._on_wireless_pick()

    def _on_wireless_pick(self):
        """Another adapter: the pages follow what it can do."""
        self._show_elm_result()
        self._on_loader()
        self._on_device_for_vbatt()

    def _wireless_note(self):
        """The Flasher page's line about flashing through the picked adapter."""
        adapter = self.selected_elm()
        if adapter is None:
            return ("Wireless: the WiCAN keeps the file on its memory card and flashes by itself, so a dropped "
                    "connection doesn't matter. Never tried on a real ECU yet: read first, then flash a spare one.")
        result = self._elm_result(adapter)
        note = f"{adapter.title}: {elm_test.describe(result)}"
        if self.tcu_picked() and elm_test.allows(result, "flash"):
            note += " Fast enough for the TCU." if elm_test.feeds(result, "tcu") else " Too slow for the TCU."
        return note

    def _boot_area_ok(self):
        """Boot area writes need a job that goes on when the connection drops: over
        a cable, or on an adapter that keeps the file and flashes by itself."""
        if not self.allow_boot_var.get() or not self.wireless_on or self.wican_does_it():
            return True
        self.allow_boot_var.set(False)
        messagebox.showinfo("Not over this connection", parent=self, message=(
            "If the connection drops while the boot area is being written, the ECU has to be opened and fixed on the "
            "bench. So over Wireless this needs an adapter that keeps the file and finishes the flash by itself, like "
            "the WiCAN Pro does for the engine ECU on its normal pins and speed. With the one you picked, this PC "
            "sends every byte.\n\nThe box is unticked now. The rest of the flash doesn't need it."))
        self._status("Boot area writes are off: they need an adapter that can finish the flash by itself, or a cable.")
        return False

    def _show_wireless_list(self):
        labels = self.settings.sort_labels("wireless", [a.label for a in self.wireless])
        self._wl_om.configure(values=labels or [""])
        if self.wireless_var.get() not in labels:
            saved = self.settings.get("wireless")
            self.wireless_var.set(saved if saved in labels else labels[0] if labels else "")

    # -- finding one -------------------------------------------------------------
    def _find_wireless(self):
        if getattr(self, "_wl_searching", False):
            return
        self._wl_searching = True
        self._refresh_btn.configure(state="disabled", text="Searching…")
        self._status("Looking for adapters over Bluetooth and Wi-Fi...")
        known = [a.device_id for a in self.wireless if getattr(a, "device_id", None)]

        def work():
            try:
                self._post("wireless_found", elm_link.find(known))
            except Exception as exc:  # noqa: BLE001 - shown to the user
                self._post("wireless_found", ([], str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def _on_wireless_found(self, found):
        adapters, note = found
        self._wl_searching = False
        self._refresh_btn.configure(state="normal")
        if adapters:
            self.wireless = adapters
            self._remember("wireless_seen", [a.saved() for a in adapters])
            self._status(f"Found {len(adapters)} wireless connection(s).")
        else:
            self._status("No wireless adapter found.")
            self._log(self.conn_log, "No wireless adapter found. Is it plugged into the car, and is Bluetooth on "
                                     "in Windows? If a phone is connected to the adapter, disconnect it there: most "
                                     "of them only take one connection.")
            self._log(self.conn_log, "  Older adapters without Bluetooth Low Energy have to be paired once in "
                                     "Windows' Bluetooth settings.")
            self._log(self.conn_log, "  WiCAN Pro: switch Bluetooth on in its own settings and pair it once in "
                                     "Windows. For Wi-Fi, connect this PC to the WiCAN's network.")
        if note:
            self._log(self.conn_log, f"  ({note})")
        self._apply_link()

    # -- jobs ----------------------------------------------------------------------
    def _wireless_run(self, work, log, prepare=False, password=None, card=True,
                      battery_for=None, speed="500", kind=None):
        """Run work(client) on the worker thread once the WiCAN is ready for it.
        Returns False if it couldn't start.

        If it wants its password or other settings, ask, then run it again.
        battery_for: "read" or "flash" shows the voltage popup first when the
        battery is low, as with the wired adapter.
        speed: the engine bus speed this needs, in kbit/s (None = doesn't matter)."""
        adapter = self.selected_wireless()
        if adapter is None:
            self._status("No wireless adapter selected (Connection page → Search)."); return False
        password = password or wican_link.PASSWORDS.get(adapter)

        def again(**kw):
            self._wireless_run(work, log, **dict({"password": password, "card": card,
                                                "battery_for": battery_for, "speed": speed, "kind": kind}, **kw))

        def job():
            client = adapter.open()
            client.speed = speed
            try:
                self._post("status", f"Connecting to {adapter.label}")
                if password:
                    client.login(password)
                    wican_link.PASSWORDS[adapter] = password
                running = client.busy(client.status())
                if prepare and not running:
                    client.fix_settings(self._cb_status())
                wrong = [] if running else client.wrong_settings()
                if wrong:
                    self._post("status", "The WiCAN isn't set up for this yet.")
                    self._post("wireless_ask", ("settings", wrong, again))
                    return
                if card and not running and not client.has_card():
                    raise wican_link.WicanError("The WiCAN has no memory card, or can't read it. The card must "
                                                "be formatted as FAT32. Cards over 32 GB come in another "
                                                "format: the WiCAN's own web page can format them.")
                volts = client.volts() if battery_for and not running else None
                if volts is not None and volts < vbatt.LOW:
                    self._post("status", f"The battery is at {volts:.1f} V.")
                    self._post("wireless_ask", ("battery", (battery_for, volts), again))
                    return
                work(client)
            except wican_link.PasswordNeeded as exc:
                wican_link.PASSWORDS.pop(adapter, None)
                self._post("status", str(exc))
                self._post("wireless_ask", ("password", str(exc), again))
            except wican_link.PairingNeeded as exc:
                raise wican_link.WicanError(
                    f"{exc}. Open Windows' Bluetooth settings, add the device whose name starts with "
                    f"\"WiC_\" and type the passkey you chose on the WiCAN, then try again. If it's already "
                    f"listed there, remove it first.") from exc
            finally:
                client.close()
        return self._run(job, log=log, wireless=True, kind=kind)

    def _through_wican(self, fn, log, kind):
        """Run a wired adapter's job `fn` with the WiCAN as the adapter."""
        adapter = self.selected_wireless()

        def work(client):
            self._not_busy(client)
            with wican_j2534.lent(adapter, client):
                fn()
        return self._wireless_run(work, log, card=False, speed=self._wican_speed(), kind=kind,
                                  battery_for=kind if kind in ("read", "flash") else None)

    def _wireless_check(self, then, log):
        """See that the adapter is ready for something that keeps it open (the
        Logger, the CAN bus page), then call then() on the UI thread."""
        if self.selected_elm() is not None:
            if self._elm_allows("log"):
                self._count_use()
                then()
            return

        def work(client):
            self._not_busy(client)
            self._post("wireless_ask", ("go", None, then))
        self._wireless_run(work, log, card=False, speed="500" if self.wican_does_it() else self._wican_speed())

    @staticmethod
    def _not_busy(client):
        st = client.status()
        if client.busy(st):
            raise wican_link.WicanError("The WiCAN is already working on an ECU. Press Flash to follow that job.")
        client.unlock(st)               # after a flash that was cut off it lets nothing else on the buses

    def _on_wireless_ask(self, ask):
        """The WiCAN wants something from the user (asked once the job has ended)."""
        if self.busy:
            self.after(100, lambda: self._on_wireless_ask(ask)); return
        what, detail, again = ask
        if what == "password":
            text = ctk.CTkInputDialog(title="WiCAN password", text=detail + "\n\nAdmin password:")
            password = text.get_input()
            if password:
                again(password=password)
        elif what == "go":
            again()
        elif what == "battery":
            if self._ask_low_battery(*detail):
                again(battery_for=None)
            else:
                self._status("Not started.")
        elif messagebox.askyesno("Set up this WiCAN?", parent=self, message=(
                "To work with NoDiCE, the WiCAN needs these settings:\n\n  • " + "\n  • ".join(detail)
                + "\n\nNoDiCE can change them now. The WiCAN restarts, which takes about half a minute.")):
            again(prepare=True)
        else:
            self._status("Nothing was changed on the WiCAN.")

    def _wireless_detect(self):
        """Connection page: open it and say what it is and whether it's ready."""
        if self.selected_elm() is not None:
            self._elm_detect(); return

        def out(text):
            self._post("log", ("conn", text))

        def work(client):
            info = client.info()
            out("  Opened OK.")
            out(f"    device:    {info.get('model', 'WiCAN Pro')} {info.get('device_id', '')}")
            out(f"    firmware:  {info.get('fw_version', '?')}")
            st = client.status()
            if client.busy(st):
                out("  It's working on an ECU right now. Press Flash on the Flasher page to follow it.")
            elif st.get("lock") in ("failed", "recovery") or st.get("phase") == "failed":
                out("  Its last flash didn't finish. Keep the ECU powered and flash the same file again.")
            elif client.has_card():
                out("  Ready.")
            else:
                out("  Ready, but it has no memory card, or can't read it. Reading and flashing the engine ECU "
                    "need one, formatted as FAT32.")
            self._post("status", "Adapter opened.")
        self._wireless_run(work, "conn", card=False)

    def _wireless_progress(self):
        def progress(done, total):
            self._post("progress_max", total)
            self._post("progress", done)
        return progress

    def _wireless_read(self, regions, out, stock, image_size):
        """Read the ECU to the WiCAN's memory card, then fetch it into `out`.

        `stock` is Volvo's loader, or None for NoDiCE's. The file is what the
        wired read makes: `image_size` big, or without that just the regions."""
        def work(client):
            say, stop = self._cb_status(), self.stop_flag.is_set
            self._not_busy(client)
            got = client.read_ecu(regions, say, self._cb_state(), self._wireless_progress(), stop, stock)
            if got is None:
                say("Stopped. Nothing was saved."); return
            image = bytearray(b"\xFF" * (image_size or 0))
            for at, data in got.items():
                if image_size:
                    image[at:at + len(data)] = data
                else:
                    image += data
            with open(out, "wb") as fh:
                fh.write(image)
            say(f"Saved {len(image)} bytes to {out}")
        self._wireless_run(work, "flasher", battery_for="read")

    def _wireless_wake(self):
        def work(client):
            client.wake_and_set_clock(self._cb_status())
        self._wireless_run(work, "dash" if self._page == "dash" else "flasher", card=False)

    def _wireless_logger_session(self, adapter):
        return wican_log.WicanLoggerSession(adapter, self.params, wican_link.PASSWORDS.get(adapter),
                                            on_status=lambda m: self._post("loggerstatus", m))

    def _wireless_flash(self, mode):
        """Flash the file, or just compare, through the WiCAN."""
        fw = self.flash_fw.get().strip()
        if not fw:
            self._status("Choose a firmware file (Flasher page)."); return
        try:
            image = fast_ops.load_full_image(fw)
        except (ValueError, OSError) as exc:
            messagebox.showwarning("Can't use this file", parent=self, message=str(exc))
            self._status("Not started -- see the message."); return
        fixed, boot = [], mode == FLASH and bool(self.allow_boot_var.get())
        if mode == FLASH:
            got = self._fix_checksums(image, (fast_ops.FULL,) if boot else fast_ops.NORMAL_AREA)
            if got is None:
                return
            image, fixed = got
            if not self._confirm_wireless_flash(fw, fixed, boot):
                return
        else:
            # Compare with what a flash would write: the corrected version, if it can be made.
            try:
                image, fixed = checksums.correct_for_flash(image, fast_ops.NORMAL_AREA)
            except ValueError:
                pass
        job = wican.build_job(image, allow_boot=True) if boot else None
        self._wireless_job(mode, image, job, fixed)
        if boot:
            self.allow_boot_var.set(False)      # boot writes are allowed for one flash only
            self._update_flash_file_info()

    WIRELESS_FLASH_TEXT = (
        "\n\nNoDiCE sends the file to the WiCAN's memory card, and the WiCAN does the rest by itself."
        "\n\nLeave the ignition on until NoDiCE says it's finished."
        "\n\nNobody has flashed a real ECU through a WiCAN yet, so have your wired adapter at hand. Proceed?")

    STAY_CLOSE_TEXT = (
        "\n\nThis one runs from this PC, over the wireless connection: keep the PC on and close to the adapter "
        "until it's finished.")

    def _wireless_stock_flash(self, plan, fixed=()):
        """Flash with Volvo's loader. `plan` is operations.flash_plan()'s, checked,
        with the checksums corrected (`fixed` says which) and confirmed."""
        try:
            job = wican.build_stock_job(plan["chunks"], plan["sbl"].chunks,
                                        plan["start"] or p1.ME9_ERASE_ALL)
        except ValueError as exc:
            messagebox.showwarning("Can't use this file", parent=self, message=str(exc))
            self._status("Not started -- see the message."); return
        self._wireless_job(FLASH, None, job, fixed)

    def _wireless_job(self, mode, image, job=None, fixed=()):
        progress = self._wireless_progress()

        def work(client):
            say, stop = self._cb_status(), self.stop_flag.is_set
            st = client.status()
            if client.busy(st):
                say("The WiCAN is already working on an ECU: following that job")
                run, what = st.get("run"), "The WiCAN's job"
            else:
                what = "Flash" if mode == FLASH else "Compare"
                if mode == FLASH:
                    self._post_fixed(fixed)
                elif fixed:
                    say(f"{len(fixed)} checksum block(s) in this file are wrong: comparing with the corrected version")
                if not client.send_job(image, say, progress, stop, job) or stop():
                    say("Stopped. Nothing was started."); return
                say("Starting the WiCAN's script")
                run = client.start(mode)
                if mode == FLASH:
                    say("From here on the WiCAN works by itself, also if this PC disconnects")
            client.follow(run, say, self._cb_state(), progress, stop)
            say(f"{what} finished.")
        self._wireless_run(work, "flasher", battery_for="flash" if mode == FLASH else "read")

    def _confirm_wireless_flash(self, fw, fixed=(), boot=False):
        if messagebox.askyesno("Confirm fast flash", parent=self, message=(
                f"This WRITES to ECU 0x{wican.ECU_ADDR:02X} through {self.wireless_var.get()}.\n\n"
                f"File: {os.path.basename(fw)}\n" + self._fixed_text(fixed) + "\n"
                "NoDiCE sends the file to the WiCAN's memory card. The WiCAN then compares every flash block and "
                "rewrites the ones that differ, by itself. "
                + ("Boot area writes are ALLOWED for this flash. If the WiCAN loses power while it writes there, "
                   "the ECU has to be opened and fixed on the bench.\n\n" if boot else
                   "The boot area and the 0x90000 block are never touched.\n\n") +
                "Leave the ignition on until NoDiCE says it's finished. If the flash stops part-way, the ECU waits "
                "in its bootloader: just flash again.\n\n"
                "Nobody has flashed a real ECU through a WiCAN yet, so have your wired adapter at hand. Proceed?")):
            return True
        self._status("Flash cancelled.")
        return False
