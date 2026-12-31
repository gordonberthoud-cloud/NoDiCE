"""P2 / P80 engine ECU (Bosch ME7): read, flash, checksums, network speed, Identify car. All on a pretend car."""

import os
import tempfile
import unittest
from unittest import mock

from nodice import checksums, checksums_me7, operations as ops
from nodice.j2534 import constants as c
from nodice.logging_params import LogParameter
from nodice.platforms import kline_bridge, me7, p1, registry
from tests import me7_car


class Device:
    name, function_library = "pretend", "pretend"


class OnCar(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for target, name, value in ((ops, "RECORD_TRAFFIC", False), (ops, "HS_BAUDRATE", 500000),
                                    (ops, "CLOCK_SETTLE_S", 0), (ops, "CLOCK_GAP_S", 0),
                                    (ops, "LISTEN_S", 0.05), (ops, "LISTEN_BRIDGE_S", 0.05)):
            p = mock.patch.object(target, name, value)
            p.start(); self.addCleanup(p.stop)
        real = ops.d2.bootloader.fall_asleep
        p = mock.patch.object(ops.d2.bootloader, "fall_asleep", lambda chans: real(chans, seconds=0.02))
        p.start(); self.addCleanup(p.stop)
        self.said = []

    def on(self, car):
        ops.HS_BAUDRATE = car.baud
        for name, value in (("acquire", lambda _path: car), ("release", lambda _lib: None)):
            p = mock.patch.object(ops.j2534.shared, name, value)
            p.start(); self.addCleanup(p.stop)
        return car

    def file(self, data, name="file.bin"):
        path = os.path.join(self.dir.name, name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def read(self, car, regions=None, size=None, platform="P2"):
        out = os.path.join(self.dir.name, "read.bin")
        whole, whole_size = ops.whole_flash(platform)
        ops.dump_regions(Device, 0x7A, regions or whole, out, size if regions else whole_size,
                         on_status=self.said.append, platform=platform)
        with open(out, "rb") as fh:
            return fh.read()

    def flash(self, path, platform="P2", **kw):
        return ops.flash_firmware(Device, 0x7A, path, platform=platform, on_status=self.said.append, **kw)


class Read(OnCar):
    def test_a_custom_read_with_the_right_loader(self):
        car = self.on(me7_car.Car())
        self.assertEqual(self.read(car, [(0x1F000, 0x20100)]), bytes(car.ecu.flash[0x1F000:0x20100]))
        self.assertEqual(car.ecu.events, ["sleep", "pbl", "loader", "wake"])
        loader = ops.load_firmware(me7.SBL_PATH).chunks[0][1]
        self.assertEqual(bytes(car.ecu.ram[me7.SBL_ADDRESS + i] for i in range(len(loader))), loader)

    def test_whole_flash_of_a_small_ecu(self):
        flash = me7_car.image(me7.SMALL, b"2X4XT ME 7.0 10N0")
        car = self.on(me7_car.Car(250000, me7_car.Ecu(flash)))
        done = []
        with mock.patch.object(me7, "flash_regions", return_value=((0x8000, 0x8400), (0x7F000, 0x81000))):
            regions = list(me7.flash_regions())
        out = os.path.join(self.dir.name, "r.bin")
        ops.dump_regions(Device, 0x7A, regions, out, me7.FULL, on_progress=done.append, platform="P80")
        with open(out, "rb") as fh:
            got = fh.read()
        self.assertEqual(len(got), me7.SMALL)
        self.assertEqual(got[0x7F000:], flash[0x7F000:])
        self.assertEqual(got[0x8000:0x8400], flash[0x8000:0x8400])
        self.assertEqual(sum(done), 0x2400)

    def test_ranges_the_loader_answers_with_zeros_are_never_asked(self):
        with mock.patch.object(ops, "D2Connection", side_effect=AssertionError("opened the adapter")):
            for lo, hi in ((0, 0x100), (0x7F00, 0x8100), (0xE000, 0xE100), (0xDF00, 0x10100), (0xFFF00, 0x100100)):
                with self.subTest(lo=lo), self.assertRaisesRegex(ValueError, "only gives access"):
                    ops.dump_regions(Device, 0x7A, [(lo, hi)], "x", platform="P2")

    def test_an_unknown_flash_chip_is_not_saved_as_zeros(self):
        self.on(me7_car.Car(ecu=me7_car.Ecu(chip_known=False)))
        with self.assertRaisesRegex(RuntimeError, "only zeros"):
            self.read(None, [(0x20000, 0x20010)])
        self.assertFalse(os.path.exists(os.path.join(self.dir.name, "read.bin")))

    def test_whole_flash_areas_follow_the_platform(self):
        self.assertEqual(ops.whole_flash("P1"), (list(p1.ME9_FLASH_REGIONS), 0x200000))
        self.assertEqual(ops.whole_flash(), ops.whole_flash("P1"))
        for plat in me7.PLATFORMS:
            self.assertEqual(ops.whole_flash(plat), ([(0x8000, 0xE000), (0x10000, 0x100000)], 0x100000))
        self.assertIsNone(ops.whole_flash("P3"))


class Flash(OnCar):
    def test_full_flash_erases_once_and_writes_the_marker_last(self):
        car = self.on(me7_car.Car())
        boot = bytes(car.ecu.flash[:0x8000])
        new = me7_car.image(seed=9)
        self.flash(self.file(new))
        self.assertEqual(car.ecu.events, ["sleep", "pbl", "loader", "erase", "wake"])
        self.assertEqual(bytes(car.ecu.flash[0x8000:0xE000]), new[0x8000:0xE000])
        self.assertEqual(bytes(car.ecu.flash[0x10000:]), new[0x10000:])
        self.assertEqual(bytes(car.ecu.flash[:0x8000]), boot)
        self.assertTrue(car.ecu.starts())
        self.assertEqual(car.wrong_speed, 0)

    def test_a_byte_that_does_not_take_keeps_the_ecu_in_its_bootloader(self):
        car = self.on(me7_car.Car())
        car.ecu.fail_write_at = 0xF8000
        with self.assertRaisesRegex(RuntimeError, "(?s)Verify failed.*flash again"):
            self.flash(self.file(me7_car.image(seed=9)))
        self.assertFalse(car.ecu.starts())
        car.ecu.fail_write_at = None                       # and it can simply be done again
        self.flash(self.file(me7_car.image(seed=9)))
        self.assertTrue(car.ecu.starts())

    def refused(self, car, path, words, **kw):
        before = bytes(car.ecu.flash)
        with self.assertRaisesRegex(ValueError, words):
            self.flash(path, **kw)
        self.assertEqual(bytes(car.ecu.flash), before)
        self.assertNotIn("erase", car.ecu.events)

    def test_files_that_do_not_fit_are_refused_before_the_erase(self):
        car = self.on(me7_car.Car())
        good = me7_car.image()
        self.refused(car, self.file(bytes(0x200000)), "complete 1 MB")
        self.refused(car, self.file(good[:0xFFFFE] + b"\xFF\xFF"), "marker")
        self.refused(car, self.file(b"\xFF" * 0x100000), "marker")
        self.refused(car, self.file(me7_car.image(name=b"X4XT ME 7.0.1 2XNC")), "talks at 250k")
        self.refused(car, self.file(good), "can't start at", start=0x20000)
        self.assertEqual(car.sent, [])
        self.refused(car, self.file(me7_car.image(me7.SMALL)), "1024 KB|512 KB of flash")

    def test_other_hardware_at_the_same_speed_is_refused(self):
        car = self.on(me7_car.Car(250000, me7_car.Ecu(me7_car.image(name=b"2X4XT ME 7.0 2XFQ"))))
        self.refused(car, self.file(me7_car.image(name=b"X4XT ME 7.0.1 2XNC")), "different ECU hardware",
                     platform="P2_250")

    def test_an_unknown_flash_chip_is_never_erased(self):
        car = self.on(me7_car.Car(ecu=me7_car.Ecu(chip_known=False)))
        with self.assertRaisesRegex(RuntimeError, "only zeros"):
            self.flash(self.file(me7_car.image()))
        self.assertNotIn("erase", car.ecu.events)
        self.assertEqual(car.ecu.events[-1], "wake")

    def test_plan(self):
        plan = ops.flash_plan(0x7A, self.file(me7_car.image()), platform="P2")
        self.assertEqual(plan["regions"], [(0x8000, 0xE000), (0x10000, 0x100000)])
        self.assertTrue(plan["me7"] and plan["checksum"]["ok"] and not plan["me9"])
        self.assertEqual(ops.start_choices(0x7A, None, "P2")[0][1], 0x8000)
        self.assertIsNone(ops.boot_area_in("P2", 0x7A, plan["regions"]))


class Checksums(unittest.TestCase):
    def test_wrong_block_is_corrected_and_nothing_else(self):
        good = me7_car.image()
        self.assertTrue(checksums_me7.check(good)["ok"])
        bad = bytearray(good); bad[0x20010] ^= 0x11
        fixed, changed = checksums_me7.correct_for_flash(bytes(bad), me7.flash_regions())
        self.assertEqual([b.start for b in changed], [0x20000])
        self.assertTrue(checksums_me7.check(fixed)["ok"])
        where = changed[0].where
        self.assertEqual([i for i in range(len(bad)) if fixed[i] != bad[i] and not where + 8 <= i < where + 16], [])

    def test_a_nodice_read_has_no_boot_area(self):
        data = bytearray(me7_car.image())
        for lo, hi in checksums_me7.UNREADABLE:
            data[lo:hi] = b"\xFF" * (hi - lo)
        res = checksums_me7.check(bytes(data))
        self.assertTrue(res["ok"])
        self.assertEqual(res["unchecked"], 1)
        self.assertIn("1 not checked", checksums_me7.summary(res))

    def test_a_damaged_entry_does_not_hide_the_rest(self):
        data = bytearray(me7_car.image())
        data[0x1F810 + 3 * 16 + 12] ^= 0xFF
        self.assertEqual([b.ok for b in checksums_me7.blocks(data)].count(False), 1)
        self.assertEqual(len(checksums_me7.blocks(data)), 12)

    def test_rules_follow_the_ecu(self):
        self.assertIs(ops.checksum_rules("P1"), checksums)
        self.assertIs(ops.checksum_rules(), checksums)
        self.assertIs(ops.checksum_rules("P2_250"), checksums_me7)
        self.assertIsNotNone(checksums_me7.problem(bytes(0x200000)))


class Network(OnCar):
    def identify(self, car, selected):
        self.on(car)
        ops.HS_BAUDRATE = registry.default_baud(selected)
        return ops.identify_car(Device, on_status=self.said.append, platform=selected)

    def test_picks_the_right_p2_from_any_selected_platform(self):
        for baud, plat in ((500000, "P2"), (250000, "P2_250")):
            for selected in ("P1", "P2", "P2_250", "P80"):
                with self.subTest(baud=baud, selected=selected):
                    car = me7_car.Car(baud, needs_bridge=baud == 250000 and selected != "P1")
                    res = self.identify(car, selected)
                    self.assertEqual((res["platform"], res["baudrate"]), (plat, baud))
                    self.assertEqual(res["ecu_parts"], ["30684626", "08677001"])
                    self.assertEqual(car.wrong_speed, 0)
                    self.assertTrue(all(not ch.open for ch in car.channels))

    P1_QUESTIONS = [(500000, bytes.fromhex(h)) for h in ("CB50B9FB00000000", "CB50B9FC00000000", "CB7AB9F000000000")]

    @staticmethod
    def klined(car):
        """Did anything at all happen on the K-line?"""
        return [e for e in car.log if e[0] in ("connect", "periodic") and e[1] == c.ISO9141]

    def test_a_silent_p2_is_asked_nothing(self):
        car = me7_car.Car(ignition=False)
        res = self.identify(car, "P2")
        self.assertIn("ignition", res["silent"])
        self.assertEqual(car.sent, [])

    def test_a_silent_p1_is_asked_as_always_and_gets_no_k_line(self):
        with mock.patch.object(ops.d2.request, "process", side_effect=RuntimeError("timeout")) as ask:
            car = me7_car.Car(ignition=False)
            res = self.identify(car, "P1")
        self.assertEqual([(a.args[1], a.args[2]) for a in ask.call_args_list],
                         [(0x50, [0xB9, 0xFB]), (0x50, [0xB9, 0xFC]), (0x7A, [0xB9, 0xF0])])
        self.assertEqual([ch.baud for ch in car.channels], [500000, 250000, 500000])
        self.assertEqual(self.klined(car), [])
        self.assertIn("P80", res["hint"])
        self.assertNotIn("silent", res)

        car = me7_car.Car(ignition=False)            # quiet network, but the modules do answer
        car.ecu.VIN = b"YV1MW682582123456"
        res = self.identify(car, "P1")
        self.assertEqual((res["platform"], car.sent), ("P1", self.P1_QUESTIONS))
        self.assertEqual(self.klined(car), [])
        self.assertNotIn("hint", res)

    def test_p1_selected_on_a_250k_car(self):
        """No K-line while finding out. Heard at 250k it's no P1, so then the K-line runs before the questions."""
        car = me7_car.Car(250000)
        res = self.identify(car, "P1")
        self.assertEqual(res["platform"], "P2_250")
        kinds = [(e[1], e[3]) for e in car.log if e[0] == "connect"]
        self.assertEqual(kinds, [(c.CAN, 500000), (c.CAN, 250000), (c.ISO9141, 10400), (c.CAN, 250000)])

    def test_a_p1_is_asked_what_it_always_was(self):
        """Same three questions at 500k, and the K-line and 250k never come into it."""
        car = me7_car.Car()
        car.ecu.VIN = b"YV1MW682582123456"
        res = self.identify(car, "P1")
        self.assertEqual(res["platform"], "P1")
        self.assertEqual(car.sent, self.P1_QUESTIONS)
        self.assertEqual({(e[1], e[3]) for e in car.log if e[0] == "connect"}, {(c.CAN, 500000)})

    def test_no_vin(self):
        self.assertEqual(ops.platform_at(None, 250000, "P1"), None)
        self.assertEqual(ops.platform_at(None, 250000, "P2"), "P2_250")
        self.assertEqual(ops.platform_at(None, 500000, "P2_250"), "P2")
        self.assertEqual(ops.platform_at("P80", 250000, "P1"), "P80")
        self.assertEqual(ops.platform_at("P1", 500000, "P2"), "P1")

    def test_the_k_line_message_only_goes_with_250k(self):
        car = self.on(me7_car.Car(250000))
        with ops.D2Connection(Device) as conn:
            self.assertIsNone(conn.bridge_error)
            self.assertEqual(car.log[:3], [
                ("connect", 0x03, 0x1000, 10400),
                ("config", 0x03, ((0x16, 0), (0x19, 60), (0x0E, 600), (0x0C, 0))),
                ("periodic", 0x03, bytes.fromhex("84401 3B2F003".replace(" ", "")), 2000)])
        self.assertFalse(any(ch.open for ch in car.channels))
        car.log.clear(); car.baud = ops.HS_BAUDRATE = 500000
        with ops.D2Connection(Device, with_ms=True):
            pass
        self.assertNotIn(c.ISO9141, [e[1] for e in car.log if e[0] == "connect"])

    def test_without_a_k_line_nothing_is_sent(self):
        """Read, flash, logger, fault codes and Identify all stop before the first message to the car."""
        params = [LogParameter(name="nmot_w", addr=0xF410, size=2)]
        path = self.file(me7_car.image(name=b"ME 7.0.1"))
        jobs = {
            "read": lambda car: self.read(car, [(0x20000, 0x20010)], platform="P2_250"),
            "flash": lambda car: self.flash(path, platform="P2_250"),
            "logger": lambda car: ops.logger_session(Device, params, None, platform="P2_250").run(
                on_values=lambda v: None, should_stop=lambda: True),
            "codes": lambda car: ops.read_volvo_dtcs(Device),
            "identify": lambda car: ops.identify_car(Device, platform="P2_250"),
        }
        for name, job in jobs.items():
            with self.subTest(name):
                car = self.on(me7_car.Car(250000, me7_car.Ecu(me7_car.image(name=b"ME 7.0.1")), kline=False))
                with mock.patch.object(ops.j2534.shared, "release") as release:
                    with self.assertRaisesRegex(RuntimeError, "Stopped before anything was sent.*K-line"):
                        job(car)
                self.assertEqual(car.sent, [])
                self.assertFalse(any(ch.open for ch in car.channels))
                self.assertEqual(release.call_count, 2 if name == "identify" else 1)

    def test_k_line_check(self):
        """It opens the K-line the way the real thing does and closes it. Nothing is sent, and CAN isn't touched."""
        car = self.on(me7_car.Car())
        with mock.patch.object(ops.j2534.shared, "release") as release:
            ok, text = ops.check_kline(Device)
            self.assertTrue(ok); self.assertIn("doesn't show that the wire", text)
            self.assertEqual(car.log, [("connect", 0x03, 0x1000, 10400),
                                       ("config", 0x03, ((0x16, 0), (0x19, 60), (0x0E, 600), (0x0C, 0)))])
            self.assertEqual((car.sent, [ch.open for ch in car.channels]), ([], [False]))
            for code, words in ((0x03, "doesn't have one"), (0x01, "doesn't have one"), (0x08, "doesn't prove"),
                                (0x06, "doesn't prove")):
                with mock.patch.object(car, "connect", side_effect=ops.j2534.J2534Error("no", code=code)):
                    ok, text = ops.check_kline(Device)
                self.assertFalse(ok); self.assertIn(words, text)
            with mock.patch.object(me7_car.Channel, "set_config", side_effect=ops.j2534.J2534Error("no", code=0x05)):
                self.assertFalse(ops.check_kline(Device)[0])
            self.assertFalse(car.channels[-1].open)
            self.assertEqual(release.call_count, 6)

    def test_logging(self):
        car = self.on(me7_car.Car(250000))
        params = [LogParameter(name="nmot_w", addr=0xF410, size=2, factor=0.25),
                  LogParameter(name="wped_w", addr=0x302D9A, size=2)]
        got = []
        ops.logger_session(Device, params, None, platform="P2_250").run(
            on_values=got.append, should_stop=lambda: len(got) >= 2)
        self.assertEqual(car.ecu.logged, [(0xF410, 2), (0x302D9A, 2)])
        self.assertEqual(got[0], {"nmot_w": 0.25, "wped_w": 2})
        self.assertEqual(car.wrong_speed, 0)


class OldPresets(unittest.TestCase):
    def test_bridge_values_are_the_old_tools(self):
        self.assertEqual((kline_bridge.KLINE_BAUD, kline_bridge.EVERY_MS), (10400, 2000))


if __name__ == "__main__":
    unittest.main()
