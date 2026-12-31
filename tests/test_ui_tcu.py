"""The Flasher page with the gearbox computer (TCU) picked, in NoDiCE's own window."""

import os
import time
import unittest
from unittest import mock

from nodice import elm_test
from nodice.platforms import tcu_aw55 as tcu
from tests.test_tcu import image
from tests.test_ui_layout import RealWindow


class TcuPage(RealWindow):
    def setUp(self):
        super().setUp()
        a = self.app
        a._show("connection"); a.platform_var.set("P1"); a._on_platform_change()
        self.boxes = mock.Mock()
        self.boxes.askokcancel.return_value = self.boxes.askyesno.return_value = True
        self.boxes.askaction.return_value = True
        for where in ("nodice.ui.tcu.messagebox", "nodice.ui.app.messagebox"):
            p = mock.patch(where, self.boxes); p.start(); self.addCleanup(p.stop)
        a.ecu_var.set("TCM 0x6E")

        def back():
            a._show("connection"); a.ecu_var.set(self.mod.ECU_PRESETS[0][0])
            for e in (a.flash_fw, a.read_out):
                e.delete(0, "end")
            a.loader_var.set(a.LOADERS[0]); a._on_loader()
        self.addCleanup(back)

    def pick(self, data, name="tcu.bin"):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as fh:
            fh.write(data)
        self.app.flash_fw.delete(0, "end"); self.app.flash_fw.insert(0, path)
        self.app._update_flash_file_info()
        return path

    def warnings(self):
        return [c.args[0] for c in self.boxes.showwarning.call_args_list]

    # -- wait for power-up (the engine ECU's, but these popups are set up here) -----
    def test_wait_for_power_up(self):
        a = self.app
        a._show("flasher"); self.pump()
        with mock.patch.object(a, "_run") as run, \
                mock.patch("nodice.ui.app.operations.wait_for_power_up") as job:
            a._catch_btn.invoke()                    # the TCU: not for it
            run.assert_not_called()
            a.ecu_var.set(self.mod.ECU_PRESETS[0][0]); self.pump()
            self.boxes.askokcancel.return_value = False
            a._catch_btn.invoke()
            run.assert_not_called()
            self.boxes.askokcancel.return_value = True
            a._catch_btn.invoke()
            run.call_args.args[0]()
            self.assertEqual(job.call_args.args[1], 0x7A)
            job.reset_mock(); run.reset_mock()
            # ELM327 kind: never refused, but told when it's slow. (An ECU that's dead can't be tested on.)
            for result, slow in ((None, "doesn't know"), ({"sends": 30}, "30 messages a second"), ({"sends": 200}, None)):
                with mock.patch.object(a, "selected_elm", return_value=mock.Mock(title="Pretend ELM")), \
                        mock.patch.object(a, "_elm_result", return_value=result):
                    a._catch_btn.invoke()
                run.assert_called_once(); run.reset_mock()
                text = self.boxes.askokcancel.call_args.kwargs["message"]
                self.assertEqual("many tries" in text, bool(slow))
                self.assertIn(slow or "", text)
        with mock.patch.object(a, "wican_does_it", return_value=True), \
                mock.patch.object(a, "_wireless_run") as wireless:
            a._catch_btn.invoke()
            client = mock.Mock(**{"busy.return_value": False})
            wireless.call_args.args[0](client)
            client.wait_for_power_up.assert_called_once()

    # -- popups ------------------------------------------------------------------
    def test_popup_each_time_the_page_is_opened_with_the_tcu(self):
        a = self.app
        a._show("flasher"); self.pump()
        self.assertEqual(self.warnings(), ["TCU: untested ever before"])
        text = self.boxes.showwarning.call_args.kwargs["message"]
        self.assertIn("UNTESTED", text); self.assertIn("Saab", text)
        a._show("flasher"); self.pump()                    # already on it
        self.assertEqual(len(self.warnings()), 1)
        a._show("logger"); a._show("flasher"); self.pump()
        self.assertEqual(len(self.warnings()), 2)

    def test_no_popup_for_the_engine_ecu(self):
        self.app.ecu_var.set(self.mod.ECU_PRESETS[0][0])
        self.app._show("flasher"); self.pump()
        self.assertEqual(self.warnings(), [])

    # -- what the page offers -------------------------------------------------------
    def test_only_tcu_choices(self):
        a = self.app
        a.loader_var.set(a.LOADERS[1]); a._on_loader()
        a._show("flasher"); self.pump()
        self.assertFalse(a._fast_loader())
        for w in (a._loader_row, a._fast_note, a._boot_box, a._compare_btn):
            self.assertFalse(w.winfo_manager())
        self.assertEqual(a.read_area_om.cget("values")[0], "Whole AW55 flash (512 KB file)")
        self.assertEqual(len(a._flash_start_om.cget("values")), 1)
        self.assertEqual(a._flash_btn.cget("text"), "Flash TCU (writes)")
        a.ecu_var.set(self.mod.ECU_PRESETS[0][0])
        self.assertTrue(a._loader_row.winfo_manager()); self.assertTrue(a._compare_btn.winfo_manager())
        self.assertEqual(a._read_area(), "whole")
        self.assertEqual(a._flash_btn.cget("text"), "Flash ECU (writes)")

    def test_file_info(self):
        info = lambda: self.app._flash_info.cget("text")
        good = image()
        self.pick(good); self.assertIn("matches the Saab method", info())
        self.pick(good[:0x7FFF0] + bytes(16)); self.assertIn("doesn't match the Saab method", info())
        self.pick(good[:1000]); self.assertIn("512 KB", info())

    # -- flash -------------------------------------------------------------------------
    def flash(self, data, choice=None):
        """Press Flash; returns the (path's bytes, kwargs) flash_firmware got, or None."""
        self.pick(data)
        self.boxes.askchoice.return_value = choice
        got = []

        def fake(device, ecu, path, **kw):
            with open(path, "rb") as fh:
                got.append((ecu, fh.read(), kw))
            return {"bytes": 0x78000}

        def run(work, **kw):
            work(); return True
        with mock.patch.object(self.mod.operations, "flash_firmware", fake), \
                mock.patch.object(self.app, "_run", run), \
                mock.patch.object(self.app, "_battery_ok_to_start", return_value=True):
            self.app._on_flash()
        return got[0] if got else None

    def test_flash_asks_untested_first_and_a_no_stops_it(self):
        self.boxes.askaction.return_value = False
        self.assertIsNone(self.flash(image()))
        self.assertEqual(self.boxes.askaction.call_args.args[0], "TCU: untested ever before")
        self.assertIn("Saab", self.boxes.askaction.call_args.kwargs["message"])
        self.assertFalse(self.boxes.askyesno.called)

    def test_good_file_flashes_as_it_is(self):
        data = image()
        ecu, sent, kw = self.flash(data)
        self.assertEqual((ecu, sent, kw["platform"]), (0x6E, data, "P1"))
        self.assertFalse(self.boxes.askchoice.called)
        self.assertIn("Never confirmed for Volvo", self.boxes.askyesno.call_args.kwargs["message"])

    def test_wrong_checksum_is_your_choice(self):
        bad = image()[:0x7FFF4] + b"\x12\x34\x56\x78" + image()[0x7FFF8:]
        self.assertIsNone(self.flash(bad, None))
        self.assertEqual(self.flash(bad, False)[1], bad)
        sent = self.flash(bad, True)[1]
        self.assertTrue(tcu.checksum(sent).ok)
        self.assertEqual(sent[0x8000:], tcu.corrected(bad)[0x8000:])
        with open(self.app.flash_fw.get(), "rb") as fh:
            self.assertEqual(fh.read(), bad, "the user's file must not change")

    def test_wrong_files_and_other_cars_are_refused(self):
        self.assertIsNone(self.flash(image() * 4))
        self.assertIn("Can't flash this file", self.warnings())
        self.app.platform_var.set("P3")                    # a non-D2 car: no gearbox support
        self.assertIsNone(self.flash(image()))
        self.assertEqual(self.boxes.showinfo.call_args.args[0], "Not for this car")
        self.app.platform_var.set("P2")                    # P2 can read the gearbox but not flash it
        self.assertIsNone(self.flash(image()))
        self.assertEqual(self.boxes.showinfo.call_args.args[0], "Reading only on this car")
        self.app.platform_var.set("P1")

    # -- read ----------------------------------------------------------------------------
    def test_read_goes_to_the_tcu_reader(self):
        a, data = self.app, image()
        out = os.path.join(self.dir, "read.bin")
        a.read_out.insert(0, out)

        def fake(device, regions, path, image_size, **kw):
            with open(path, "wb") as fh:
                fh.write(data)
            return {"bytes": len(data), "path": path, "complete": True}

        def run(work, **kw):
            work(); return True
        with mock.patch.object(self.mod.operations, "read_tcu", side_effect=fake) as read, \
                mock.patch.object(a, "_run", run), mock.patch.object(a, "_battery_ok_to_start", return_value=True):
            a._on_read(); self.pump()
        self.assertEqual(read.call_args.args[1:4], ([(0, 0x80000)], out, 0x80000))
        self.assertIn("hours", self.boxes.askokcancel.call_args.kwargs["message"])
        time.sleep(0.2); self.pump()
        self.assertIn("matches the Saab method", a.flasher_log.get("1.0", "end"))

    def test_p2_reads_the_gearbox_not_the_me7_engine(self):
        """On P2 the engine is a Bosch ME7, but picking TCM 0x6E must read the
        gearbox (AW55 or TF-80SC), never run the ME7 engine read."""
        a = self.app
        a.platform_var.set("P2"); a._on_platform_change()
        self.addCleanup(lambda: (a.platform_var.set("P1"), a._on_platform_change()))
        a.ecu_var.set("TCM 0x6E")
        self.assertTrue(a.tcu_picked())
        self.assertFalse(a.me7_picked(), "the gearbox, not the engine")
        self.assertEqual(a._read_areas(), self.mod.TCU_READ_AREAS)
        out = os.path.join(self.dir, "p2tcu.bin")
        a.read_out.delete(0, "end"); a.read_out.insert(0, out)

        def fake(device, regions, path, image_size, **kw):
            with open(path, "wb") as fh:
                fh.write(b"\x00" * 16)
            return {"bytes": 16, "path": path, "complete": True}

        def run(work, **kw):
            work(); return True
        for area_label, want_gearbox in (("AW55: custom address and size...", "aw55"),
                                         ("TF-80SC: custom address and size...", "tf80")):
            a.read_area_var.set(area_label); a._on_read_area()
            a.read_addr.delete(0, "end"); a.read_addr.insert(0, "0x100")
            a.read_size.delete(0, "end"); a.read_size.insert(0, "0x10")
            with mock.patch.object(self.mod.operations, "read_tcu", side_effect=fake) as read, \
                    mock.patch.object(a, "_run", run), \
                    mock.patch.object(a, "_battery_ok_to_start", return_value=True):
                a._on_read(); self.pump()
            self.assertEqual(read.call_args.kwargs["platform"], "P2")
            self.assertEqual(read.call_args.kwargs["gearbox"], want_gearbox)

    # -- ELM327-type adapters ------------------------------------------------------------
    def test_the_adapters_own_test_decides(self):
        a, picked = self.app, mock.Mock(title="Pretend ELM")
        a.read_out.insert(0, os.path.join(self.dir, "read.bin"))
        a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, __file__)
        for level, feeds, reads, flashes in (("log", 200, False, False), ("read", 200, True, False), ("flash", 30, True, True),
                                             ("flash", 10, True, True),
                                             (None, 0, False, False)):
            result = level and {"version": elm_test.VERSION, "level": level, "feeds": feeds, "protocol": "d2"}
            with self.subTest(level, feeds=feeds), mock.patch.object(a, "selected_elm", lambda: picked), \
                    mock.patch.object(a, "_elm_result", lambda _a: result), \
                    mock.patch("nodice.ui.limits.messagebox", mock.Mock()) as said, \
                    mock.patch.object(a, "_tcu_read") as read, mock.patch.object(a, "_tcu_flash") as flash:
                said.askyesno.return_value, said.askaction.return_value = False, True
                for loader in a.LOADERS:
                    a.loader_var.set(loader)
                    a._on_flash()
                    self.assertEqual(flash.called, flashes)
                    self.assertEqual(said.showinfo.called or said.askyesno.called, not flashes)
                    self.assertEqual(said.askaction.called, feeds == 10)     # slow: warned, not stopped
                    if feeds == 10:
                        self.assertIn("Nobody knows whether this control unit gives up",
                                      said.askaction.call_args.kwargs["message"])
                    said.askaction.reset_mock(); said.showinfo.reset_mock(); said.askyesno.reset_mock(); flash.reset_mock()
                a._on_read()
                self.assertEqual(read.called, reads)

    # -- Logger and Wireless ---------------------------------------------------------------
    def test_logger_channels(self):
        a, old = self.app, self.app.params
        try:
            a.params = []; a._tcu_add()
            self.assertEqual(len(a.params), len(tcu.CHANNELS))
            a._tcu_add(); self.assertEqual(len(a.params), len(tcu.CHANNELS))
            self.assertIsNone(a._param_problem())
            from nodice.logging_params import LogParameter
            a.params.append(LogParameter(name="rpm", addr=0x7FB1C4))
            self.assertIn("on their own", a._param_problem())
            self.assertIn("Transmission (TCU) channels, automatics", [e[0] for e in a._add_btn.menu_entries if e])
            a.platform_var.set("P2"); a._on_platform_change()   # P2 has a gearbox too
            self.assertIn("Transmission (TCU) channels, automatics", [e[0] for e in a._add_btn.menu_entries if e])
            a.platform_var.set("P3"); a._on_platform_change()   # a non-D2 car does not
            self.assertNotIn("Transmission (TCU) channels, automatics",
                             [e[0] for e in a._add_btn.menu_entries if e])
        finally:
            a.platform_var.set("P1"); a._on_platform_change()
            a.params = old; a._refill_tree()


if __name__ == "__main__":
    unittest.main()
