"""NoDiCE's P1 loaders are ME9.0 code: no other ECU may ever be sent one. The ME7
engine ECU of a P2 / P80 gets its own built-in loader (test_me7.py)."""

import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from nodice import operations as ops
from nodice.formats import load_firmware
from nodice.platforms import me7, p1, registry
from tests import me7_car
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
                for ecu, sbl, words in ((0x50, None, "no built-in bootloader"),
                                        (0x7A, p1.ME9_SBL_PATH, "is for the P1 ME9.0")):
                    with self.subTest(platform=plat, sbl=sbl):
                        with self.assertRaisesRegex(ValueError, words):
                            ops.dump_regions(None, ecu, [(0x20000, 0x20100)], self.file + ".out",
                                             sbl_path=sbl, platform=plat)
                        with self.assertRaisesRegex(ValueError, words):
                            ops.flash_firmware(None, ecu, self.file, sbl_path=sbl, platform=plat)

    def test_each_platform_gets_its_own_loader(self):
        for plat in (None, "P1"):
            self.assertEqual(ops.resolve_sbl(0x7A, None, plat), p1.ME9_SBL_PATH)
        for plat in OTHERS:
            self.assertEqual(ops.resolve_sbl(0x7A, None, plat), me7.SBL_PATH)
            self.assertIsNone(ops.resolve_sbl(0x50, None, plat))
        self.assertIsNone(ops.resolve_sbl(0x7A, None, "P3"))
        self.assertEqual(load_firmware(me7.SBL_PATH).call, 0x31C000)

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
    def setUp(self):
        super().setUp()
        self.addCleanup(self.app.platform_var.set, "P1")
        self.addCleanup(self.app.loader_var.set, self.app.LOADERS[0])

    def test_the_wrong_loader_is_refused_with_a_reason(self):
        a, box = self.app, self.mod.messagebox
        a.read_out.delete(0, "end"); a.read_out.insert(0, "x.bin")
        a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, "y.bin")
        self.addCleanup(a.flash_sbl.delete, 0, "end")
        with mock.patch.object(a, "_adapter_allows", return_value=True), \
                mock.patch.object(a, "_boot_area_ok", return_value=True), \
                mock.patch.object(a, "_run", side_effect=AssertionError("started a job")), \
                mock.patch.object(box, "showwarning") as warn:
            a.flash_sbl.insert(0, p1.ME9_SBL_PATH)
            for plat in OTHERS:
                a.platform_var.set(plat); self.pump(1)
                for press in (a._on_read, a._on_flash):
                    warn.reset_mock(); press()
                    self.assertIn("Nothing was sent to the car", warn.call_args.kwargs["message"])

    def test_the_page_follows_the_platform(self):
        a = self.app
        a.loader_var.set(a.LOADERS[1])                  # chosen for a P1 earlier
        for plat in OTHERS:
            a.platform_var.set(plat); self.pump(1)
            self.assertEqual(ops.HS_BAUDRATE, registry.default_baud(plat))
            self.assertFalse(a._fast_loader())
            self.assertEqual(a._loader_row.winfo_manager(), "")
            self.assertEqual([v for _, v in a._read_areas()], ["whole", "custom"])
            self.assertEqual(a._flash_start(), 0x8000)
            self.assertEqual(a._flash_regions(), me7.flash_regions())
            self.assertTrue(a._loader_ok())
        a.platform_var.set("P1"); self.pump(1)
        self.assertEqual(ops.HS_BAUDRATE, 500000)
        self.assertTrue(a._fast_loader())
        self.assertNotEqual(a._loader_row.winfo_manager(), "")
        self.assertEqual(len(a._read_areas()), 4)
        a.loader_var.set(a.LOADERS[0])
        self.assertEqual(a._flash_start(), 0x20000)
        self.assertEqual(a._flash_regions(), p1.ME9_FLASH_REGIONS)

    def test_file_info_and_flash_of_an_me7(self):
        a = self.app
        self.addCleanup(a.flash_fw.delete, 0, "end")
        folder = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "r.bin")
        data = bytearray(me7_car.image()); data[0x20010] ^= 1
        with open(path, "wb") as fh:
            fh.write(data)
        a.platform_var.set("P2"); self.pump(1)
        a.flash_fw.delete(0, "end"); a.flash_fw.insert(0, path); a._update_flash_file_info()
        text = a._flash_info.cget("text")
        self.assertIn("ME7_500", text); self.assertIn("1 wrong checksum", text)
        with mock.patch.object(a, "_adapter_allows", return_value=True), \
                mock.patch.object(a, "_battery_ok_to_start", return_value=True), \
                mock.patch.object(a, "selected_device", return_value=SimpleNamespace(name="x", label="x", function_library="x")), \
                mock.patch.dict(a.settings.data, {"flash_warning": False}), \
                mock.patch.object(self.mod.messagebox, "askyesno", return_value=True) as ask, \
                mock.patch.object(ops, "flash_firmware", return_value={"bytes": 1}) as flash, \
                mock.patch.object(a, "_run", side_effect=lambda work, **_k: work() or True):
            a._on_flash()
            self.assertIn("NEVER flashed", ask.call_args.kwargs["message"])
            self.assertEqual(flash.call_args.kwargs["platform"], "P2")
            a.platform_var.set("P2_250"); self.pump(1)
            self.assertIn("won't flash", a._flash_info.cget("text"))
            flash.reset_mock()
            with mock.patch.object(self.mod.messagebox, "showwarning") as warn:
                a._on_flash()
            self.assertIn("talks at 500k", warn.call_args.kwargs["message"]); flash.assert_not_called()

    def test_identify_says_what_it_found(self):
        a, said = self.app, []
        res = {"vin": "YV1SJ527542123456", "car": {}, "platform": "P2", "baudrate": 500000, "ecu_error": "timeout",
               "vin_raw": b"1"}
        with mock.patch.object(a, "selected_device", return_value=SimpleNamespace(name="x", label="x")), \
                mock.patch.object(a, "_post", side_effect=lambda _k, v: said.append(v)), \
                mock.patch.object(ops, "identify_car", side_effect=[res, {"silent": ops.NOTHING_HEARD}]), \
                mock.patch.object(a, "_run", side_effect=lambda work, **_k: work()):
            a._on_identify()
            text = str(said); said.clear()
            self.assertIn("500k (found by listening)", text); self.assertIn("don't read or flash it", text)
            a._on_identify()
            self.assertIn("ignition ON", str(said))

    def test_identify_sets_the_platform_and_speed(self):
        a = self.app
        a.baud_var.set("500000")
        a._on_identified({"platform": "P2_250", "baudrate": 250000, "car": {}})
        self.assertEqual((a.selected_platform(), a.selected_baud(), ops.HS_BAUDRATE), ("P2_250", 250000, 250000))
        a._on_identified({"silent": "x"})
        self.assertEqual(a.selected_platform(), "P2_250")

    # -- the K-line that 250k cars need ------------------------------------------------
    def job(self, platform, answer=(True, "K-line fine"), **kw):
        """Run a job for this platform: (did it run, the K-line checks, what it said)."""
        a, ran = self.app, []
        a.platform_var.set(platform); a.baud_var.set("")
        with mock.patch.object(a, "selected_device", return_value=SimpleNamespace(name="x", label="x", function_library="x")), \
                mock.patch.object(a, "_platform_ok", return_value=True), \
                mock.patch.object(self.mod, "_write_error_log", return_value=None), \
                mock.patch.object(ops, "check_kline", return_value=answer) as check:
            self.assertTrue(a._run(lambda: ran.append(1), log="conn", **kw))
            for _ in range(100):
                self.pump(1)
                if not a.busy:
                    break
        self.assertFalse(a.busy)
        return bool(ran), check.call_count, a.conn_log.get("1.0", "end")

    def test_only_250k_volvos_get_the_k_line_check(self):
        for plat in registry.PLATFORMS:
            needs = plat in ("P2_250", "P80")
            with self.subTest(plat):
                self.assertEqual(self.job(plat, kind="read")[:2], (True, int(needs)))
        self.assertEqual(self.job("P80", car=False)[:2], (True, 0))      # Identify, Detect adapter

    def test_no_k_line_stops_the_job_before_it_starts(self):
        ran, _n, said = self.job("P2_250", (False, "No K-line: xyz"))
        self.assertFalse(ran)
        self.assertIn("nothing was sent to the car. No K-line: xyz", said)

    def test_k_line_button(self):
        a = self.app
        a.platform_var.set("P1")
        dev = SimpleNamespace(name="Mongoose", label="x", function_library="x")
        with mock.patch.object(a, "selected_device", return_value=dev), \
                mock.patch.object(ops, "check_kline", return_value=(True, "opened, but the wire isn't proven")):
            a._on_kline(); self.pump(20)
            self.assertIn("the wire isn't proven", a.conn_log.get("1.0", "end"))
            with mock.patch.object(a, "_can_only", return_value=True), \
                    mock.patch.object(ops, "check_kline", side_effect=AssertionError("no point")):
                a._on_kline()
            self.assertIn("only does CAN here", a.conn_log.get("1.0", "end"))

    def test_can_only_adapters_are_off_for_250k_cars_only(self):
        a = self.app
        with mock.patch.object(a, "_can_only", return_value=True):
            for plat, off in (("P1", False), ("P2", False), ("P2_250", True), ("P80", True), ("P3", False)):
                a.platform_var.set(plat)
                for need in ("log", "read", "body"):
                    self.assertEqual("K-line" in a._why_not(need), off, (plat, need))
            a.platform_var.set("P80")
            with mock.patch.object(self.mod.messagebox, "showinfo") as info:
                self.assertFalse(a._adapter_allows("read"))
            self.assertIn("K-line", info.call_args.kwargs["message"])

    def test_the_logger_checks_it_too(self):
        a = self.app
        for plat, checks in (("P1", 0), ("P80", 1)):
            session = mock.Mock(parameters=[])
            with mock.patch.object(a, "selected_device", return_value=SimpleNamespace(name="x", label="x", function_library="x")), \
                    mock.patch.object(ops, "logger_session", return_value=session), \
                    mock.patch.object(self.mod, "_write_error_log", return_value=None), \
                    mock.patch.object(ops, "check_kline", return_value=(False, "No K-line")) as check:
                a.platform_var.set(plat); a.baud_var.set("")
                a._connect_logger(a.selected_device())
                a._logger_thread.join(5); self.pump(20)
            self.assertEqual((check.call_count, session.run.call_count), (checks, 1 - checks), plat)
            self.assertFalse(a._connected)


if __name__ == "__main__":
    unittest.main()
