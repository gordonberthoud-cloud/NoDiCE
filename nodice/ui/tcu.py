"""The Flasher page and Logger entries for the automatic gearbox computer (TCU, 0x6E).

Gordon (2026-12-23): build it all, flashing included, with an "untested ever
before" popup when the Flasher page is opened with the TCU picked and again
when Flash is pressed, and a warning about the checksums, which work like
Saab's for now. Everything runs through _run, so Wired and Wireless are alike.
"""

import os

from .. import operations
from ..platforms import registry as platforms
from ..platforms import tcu_aw55, tcu_tf80
from . import dialogs as messagebox
from . import theme

UNTESTED_TITLE = "TCU: untested ever before"

# value -> (gearbox, whole). The AW55 (A7) can read its whole 512 KB flash; the
# TF-80SC (B4) size isn't known, so it's offered as a custom range only.
TCU_READ_AREAS = (
    ("Whole AW55 flash (512 KB file)", "tcu"),
    ("AW55: custom address and size...", "custom"),
    ("TF-80SC: custom address and size...", "tf80_custom"),
)
_TCU_GEARBOX = {"tcu": "aw55", "custom": "aw55", "tf80_custom": "tf80"}


class TcuMixin:
    """Part of the main window."""

    def tcu_picked(self):
        return self.selected_ecu() == tcu_aw55.TCM

    # -- popups -------------------------------------------------------------------
    def _tcu_page_warning(self):
        """Shown each time the Flasher page is opened with the TCU picked."""
        if self._page != "flasher" or not self.tcu_picked():
            return
        read_only = self.selected_platform() != "P1"
        tail = ("On this car NoDiCE can only READ the gearbox (the AW55 or the TF-80SC -- pick which under the "
                "read area); flashing the gearbox is built only for the P1 AW55."
                if read_only else
                "Reading works for the Aisin AW55-50/51 and, on later P2/P80, the TF-80SC (pick which under the "
                "read area). Flashing is only built for the AW55 (the Saab method). Try it on a spare TCU first.")
        messagebox.showwarning(UNTESTED_TITLE, parent=self, message=(
            f"The gearbox computer (TCU) is picked.\n\n{tcu_aw55.UNTESTED}\n\n"
            "Reading only asks the TCU for its memory. Flashing erases it: if that goes wrong, the car may not "
            "drive until the TCU is fixed or replaced.\n\n"
            f"{tcu_aw55.CHECKSUM_WARNING}\n\n" + tail))

    def _tcu_here(self, flashing=False):
        """False, after saying so, if this car's gearbox isn't supported. Reading
        is for P1/P2/P80; flashing is P1-only (the AW55 -- later cars may be a
        TF-80SC, which NoDiCE can read but not flash)."""
        plat = self.selected_platform()
        if not platforms.has_cap(plat, "tcu"):
            messagebox.showinfo("Not for this car", parent=self, message=(
                f"NoDiCE's gearbox (TCU) support is for the Volvo D2 cars (P1, P2, P80), not {platforms.label(plat)}. "
                "Nothing was sent to the car."))
            self._status("Not started: no TCU support for this platform.")
            return False
        if flashing and plat != "P1":
            messagebox.showinfo("Reading only on this car", parent=self, message=(
                f"NoDiCE can read the gearbox on {platforms.label(plat)} but only FLASH it on the P1 "
                "(the Aisin AW55). The later cars may have a TF-80SC, which isn't built. Nothing was sent to the car."))
            self._status("Not started: gearbox flashing is P1-only.")
            return False
        return True

    # -- Flasher page ---------------------------------------------------------------
    def _tcu_file_info(self, path, data):
        """(text, color) for the line under the file picked on the Flash card."""
        try:
            base = int(self.flash_base.get(), 0)
            chunks = tcu_aw55.flash_chunks(operations.load_firmware(path, base_address=base), base)
        except (ValueError, OSError) as exc:
            return "✖  " + str(exc), theme.BAD_TEXT
        cs = tcu_aw55.checksum(tcu_aw55.chunks_image(chunks))
        head = f"512 KB TCU file ({len(data):,} bytes)  •  "
        if cs.ok:
            return (f"✔  {head}checksum matches the Saab method (never confirmed for Volvo)", theme.OK_TEXT)
        return (f"⚠  {head}checksum doesn't match the Saab method. You choose what to do when you flash.", theme.AMBER)

    def _tcu_read(self, d, p, out):
        if not self._tcu_here():
            return
        area = self._read_area()
        gearbox = _TCU_GEARBOX.get(area, "aw55")
        whole = area == "tcu"
        if whole:
            regions, image_size = [tcu_aw55.WHOLE], tcu_aw55.IMAGE_SIZE
        else:
            try:
                start = int(self.read_addr.get(), 0); size = int(self.read_size.get(), 0)
            except ValueError:
                self._status("Start address and size must be numbers (e.g. 0x8000, 0x1000)."); return
            if start < 0 or size <= 0 or start + size > 0x1000000:
                self._status("Read inside 0x0-0xFFFFFF, at least 1 byte."); return
            regions, image_size = [(start, start + size)], None
        total = sum(hi - lo for lo, hi in regions)
        plat = self.selected_platform()

        def work():
            inc = self._cb_progress(total)
            operations.last_traffic_log = None
            try:
                res = operations.read_tcu(d, regions, out, image_size, pins=p, on_status=self._cb_status(),
                                          on_progress=inc, should_stop=self._should_stop_or_pause, platform=plat,
                                          gearbox=gearbox)
                self._post("log", ("flasher", f"  Read {res['bytes']} bytes of the TCU -> {res['path']}"))
                if whole and res["complete"]:
                    self._post("log", ("flasher", "  " + self._tcu_checksum_note(out)))
            finally:
                self._note_traffic_log()
        if not self._read_time_ok(total, took=(
                f"{tcu_aw55.UNTESTED}\n\nNobody knows how long this takes. If the TCU only gives one byte at a time, "
                "the whole 512 KB can take hours. The loading bar shows how fast it goes, and Stop keeps what "
                "was read so far. The TCU keeps running normally while it's read.")):
            self._status("Read not started."); return
        if not self._battery_ok_to_start("read"):
            self._status("Read not started."); return
        self._run(work, kind="read")

    @staticmethod
    def _tcu_checksum_note(path):
        """After a whole read: does Saab's checksum fit this file? A stock TCU
        that matches is the proof that Volvo uses the same method."""
        with open(path, "rb") as fh:
            cs = tcu_aw55.checksum(fh.read())
        if cs.ok:
            return (f"Checksum: matches the Saab method ({cs.calc:08X}). If this TCU was never tuned, "
                    "Volvo uses the same method.")
        return (f"Checksum: does NOT match the Saab method (file {cs.stored:08X}, Saab's would be {cs.calc:08X}). "
                "If this TCU was never tuned, Volvo's method is different: don't let NoDiCE correct it.")

    def _tcu_flash(self, d, p, fw, sbl, base):
        """The Flash button with the TCU picked."""
        if not self._tcu_here(flashing=True):
            return
        if not messagebox.askaction(UNTESTED_TITLE, parent=self, action="I understand, go on", message=(
                f"{tcu_aw55.UNTESTED}\n\n"
                "A flash that fails or stops part-way can leave the car unable to drive. The TCU should then still "
                "take another flash, because its boot area isn't touched, but that's untested too: it may have to "
                "be taken out and fixed on the bench, or replaced.\n\n"
                f"{tcu_aw55.CHECKSUM_WARNING} A wrong checksum may stop the TCU from working.\n\n"
                "Use a spare TCU, and read and keep a backup of it first.")):
            self._status("Flash cancelled."); return
        ecu = tcu_aw55.TCM
        try:
            plan = operations.flash_plan(ecu, fw, base, sbl)
        except (ValueError, OSError) as exc:
            messagebox.showwarning("Can't flash this file", parent=self, message=str(exc))
            self._status("Flash not started -- see the message."); return
        image = tcu_aw55.chunks_image(plan["chunks"])
        cs = tcu_aw55.checksum(image)
        correct = False
        if not cs.ok:
            correct = messagebox.askchoice("TCU checksum", parent=self, message=(
                f"This file's checksum is {cs.stored:08X}. With the Saab method it would be {cs.calc:08X}.\n\n"
                f"{tcu_aw55.CHECKSUM_WARNING}\n\n"
                "• You changed the file: correct it the Saab way.\n"
                "• It's a stock file, straight from a TCU: then Volvo's method is different, and correcting would "
                "break it. Flash it as it is.\n\n"
                "Your file isn't changed either way."),
                choices=(("Flash as it is", False), ("Correct the Saab way", True)))
            if correct is None:
                self._status("Flash cancelled."); return
        state = (f"matches the Saab method ({cs.calc:08X})" if cs.ok else
                 f"corrected the Saab way ({cs.stored:08X} to {cs.calc:08X})" if correct else
                 f"left as it is ({cs.stored:08X}), doesn't match the Saab method")
        lo, hi = plan["regions"][0][0], plan["regions"][-1][1]
        if not messagebox.askyesno("Confirm TCU flash", parent=self, message=(
                f"This ERASES and WRITES the gearbox computer (0x{ecu:02X}).\n\n"
                f"File: {os.path.basename(fw)}\n"
                f"Writes: 0x{lo:X}-0x{hi - 1:X} (0x{plan['bytes']:X} bytes). The boot area below 0x{lo:X} isn't touched.\n"
                f"Checksum: {state}. Never confirmed for Volvo.\n\n"
                "Car standing still, in P, engine off, ignition on. Don't touch the ignition until it's finished."
                + (self.STAY_CLOSE_TEXT if self.wireless_on else "")
                + "\n\nNever tested by anyone. Proceed?")):
            self._status("Flash cancelled."); return
        copy = None
        if correct:
            copy = self._corrected_copy(tcu_aw55.corrected(image), os.path.splitext(fw)[0] + ".bin")
            if copy is None:
                return
        # The copy is always a whole image from address 0, whatever the file was.
        source, base = (copy.path, 0) if copy else (fw, base)
        plat = self.selected_platform()

        def work():
            inc = self._cb_progress(plan["bytes"])
            operations.last_traffic_log = None
            self._post("log", ("flasher", f"  TCU checksum: {state}."))
            try:
                res = operations.flash_firmware(d, ecu, source, base_address=base, pins=p, sbl_path=sbl,
                                                on_status=self._cb_status(), on_state=self._cb_state(),
                                                on_progress=inc, should_stop=self._should_stop_or_pause,
                                                platform=plat, on_address=self._cb_address())
                self._post("log", ("flasher", f"  TCU flash finished: wrote 0x{res['bytes']:X} bytes."))
            finally:
                if copy is not None:
                    copy.remove()
                self._note_traffic_log()
        ready = self._battery_ok_to_start("flash")
        if not ready:
            self._status("Flash not started.")
        if not (ready and self._run(work, kind="flash")) and copy is not None:
            copy.remove()

    # -- Logger -----------------------------------------------------------------------
    def _tcu_add(self):
        """P1: add the gearbox computer's live values."""
        if self._params_locked():
            return
        have = {p.name for p in self.params}
        new = [p for p in tcu_aw55.log_parameters() if p.name not in have]
        self.params.extend(new)
        self._refill_tree()
        self._status(f"Added {len(new)} transmission (TCU) channel(s). Read-only. Never tested: they come from a "
                     "2005 XC70, so check that the values make sense.")
