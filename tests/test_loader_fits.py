"""NoDiCE's built-in loaders are P1 ME9.0 code: no other ECU may ever be sent one."""

import os
import tempfile
import unittest
from unittest import mock

from nodice import operations as ops
from nodice.platforms import p1, registry
from tests.test_ui_layout import RealWindow, SCREEN

OTHERS = ("P2", "P2_250", "P80")


class Operations(unittest.TestCase):
    def setUp(self):
        fd, self.file = tempfile.mkstemp(suffix=".bin")
        os.write(fd, b"\x12" * 0x100); os.close(fd)
        self.addCleanup(os.remove, self.file)

    def test_read_and_flash_stop_before_any_car_traffic(self):
        with mock.patch.object(ops, "D2Connection", side_effect=AssertionError("opened the adapter")):
            for plat in OTHERS:
                for sbl, words in ((None, "no built-in bootloader"), (p1.ME9_SBL_PATH, "is for the P1 ME9.0")):
                    with self.subTest(platform=plat, sbl=sbl):
                        with self.assertRaisesRegex(ValueError, words):
                            ops.dump_regions(None, 0x7A, [(0x20000, 0x20100)], self.file + ".out",
                                             sbl_path=sbl, platform=plat)
                        with self.assertRaisesRegex(ValueError, words):
                            ops.flash_firmware(None, 0x7A, self.file, sbl_path=sbl, platform=plat)

    def test_p1_is_as_before(self):
        for plat in (None, "P1"):
            for fast in (False, True):
                self.assertIsNone(ops.loader_problem(plat, 0x7A, None, fast))
        with mock.patch.object(ops, "D2Connection", side_effect=ConnectionError("got as far as the adapter")):
            with self.assertRaisesRegex(ConnectionError, "adapter"):
                ops.dump_regions(None, 0x7A, [(0x20000, 0x20100)], self.file + ".out", platform="P1")

    def test_another_loader_that_was_picked_is_allowed(self):
        with mock.patch.object(ops, "load_firmware", return_value=mock.Mock(call=0x31C000)):
            self.assertIsNone(ops.loader_problem("P2", 0x7A, "me7.vbf"))

    def test_the_fast_loader_is_p1_only(self):
        for plat in registry.PLATFORMS:
            self.assertEqual(ops.loader_problem(plat, 0x7A, None, fast=True) is None, plat == "P1", plat)


@unittest.skipUnless(SCREEN, "needs a screen")
class Page(RealWindow):
    def test_the_buttons_say_so_and_start_nothing(self):
        a, box = self.app, self.mod.messagebox
        self.addCleanup(a.platform_var.set, "P1")
        self.addCleanup(a.loader_var.set, a.LOADERS[0])
        a.read_out.delete(0, "end"); a.read_out.insert(0, "x.bin")
        a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, "y.bin")
        with mock.patch.object(a, "_adapter_allows", return_value=True), \
                mock.patch.object(a, "_boot_area_ok", return_value=True), \
                mock.patch.object(a, "_run", side_effect=AssertionError("started a job")), \
                mock.patch.object(box, "showwarning") as warn:
            for plat in OTHERS:
                a.platform_var.set(plat); self.pump(1)
                self.assertEqual(ops.HS_BAUDRATE, registry.default_baud(plat))
                for loader in a.LOADERS:
                    a.loader_var.set(loader)
                    for press in (a._on_read, a._on_flash) + ((a._on_compare,) if loader == a.LOADERS[1] else ()):
                        warn.reset_mock(); press()
                        self.assertIn("Nothing was sent to the car", warn.call_args.kwargs["message"])
            a.platform_var.set("P1"); self.pump(1)
            self.assertEqual(ops.HS_BAUDRATE, 500000)
            for loader in a.LOADERS:
                a.loader_var.set(loader); warn.reset_mock()
                self.assertTrue(a._loader_ok()); warn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
