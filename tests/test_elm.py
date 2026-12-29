"""ELM327-type adapters (nodice/elm_*.py): the same jobs as with a
wired one and the test that decides what an adapter is good for, against a
pretend adapter and car."""

import dataclasses
import os
import select
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from nodice import ble_http, elm_j2534, elm_link, elm_test, fast_ops, operations, vbatt, wican_link
from nodice import fastloader as fl
from nodice.can.frame import CanFrame
from nodice.elm_link import BASE, ElmAdapter
from nodice.j2534 import constants as c
from nodice.j2534 import shared
from nodice.j2534.errors import J2534Error
from nodice.logging_params import LogParameter
from nodice.platforms import p1
from nodice.protocols.d2 import bootloader as bl

from tests.elm_host import ElmCar, PretendElm, UdsEcu, VolvoLoader, adapter
from tests.fastloader_sim import SimEcu, build_sim
from tests.test_fastloader import make_image as random_image

VIN = b"YV1MW682X72123456"
SIM = build_sim()


def car(boot=None):
    out = ElmCar(boot)
    out.modules["hs"] = {0x50: {b"\xB9\xFB": VIN},
                         0x7A: {b"\xAE\x11": bytes.fromhex("740C"), b"\xAF\x11": b"\0", b"\xB9\xF0": b"30711111AB 1234"}}
    out.chatter["hs"] = [(0x01A0600B, bytes(range(8))), (0x00400067, bytes.fromhex("7A7A000000000000"))]
    return out


class Base(unittest.TestCase):
    many = 200                    # questions in the long test: it takes 900

    def setUp(self):
        self.said = []
        for patch in (mock.patch.object(operations, "_new_recorder", lambda *a, **k: None),
                      mock.patch.object(fast_ops, "_new_recorder", lambda *a, **k: None)):
            patch.start(); self.addCleanup(patch.stop)

    def adapter(self, the_car=None, **how):
        self.car = the_car or car()
        self.elm = PretendElm(self.car, **how)
        out = adapter(self.elm)
        self.addCleanup(lambda: self.assertFalse(shared.is_open(out)))
        return out

    def measure(self, a, platform="P1", **kw):
        with mock.patch.object(elm_test, "MANY", self.many):
            return elm_test.run(a, platform, on_status=self.said.append, **kw)


class Jobs(Base):
    """The wired code, unchanged, over one of these adapters."""

    def test_every_d2_button(self):
        a = self.adapter()
        self.assertTrue(operations.test_connection(a)["ok"])
        res = operations.read_identity(a, on_status=self.said.append, platform="P1")
        self.assertEqual(res["vin"], VIN.decode())
        self.assertIn("ecu_raw", res)
        self.assertTrue(operations.read_volvo_dtcs(a))
        operations.clear_volvo_dtcs(a)
        self.assertIn(("hs", 0xFFFFE, bytes.fromhex("CB7AAF1100000000"), True), self.car.got)
        info = operations.identify_adapter(a)
        self.assertEqual((info["firmware"], info["api"]), ("ELM327 v2.2", "04.04"))

    def test_wait_for_power_up(self):
        """The ECU's power comes on after 1 s; here it listens long enough for a slow adapter too."""
        a, start, usual, ecu = self.adapter(), time.monotonic(), self.car.send, {}

        def send(can_id, data, wide, bus="hs"):
            if bus == "hs" and data[:2] == b"\xFF\x86":
                ecu["caught"] = ecu.get("caught") or 1 <= time.monotonic() - start < 2
                return []
            if bus == "hs" and data[:2] == b"\x7A\xC0":
                return [(0x00400021, b"\x7A\xC6" + bytes(6))] if ecu.get("caught") else []
            return usual(can_id, data, wide, bus)
        self.car.send = send
        self.assertTrue(operations.wait_for_power_up(a, 0x7A, on_status=self.said.append, seconds=8))
        self.assertIn("Caught it", self.said[-1])
        self.assertFalse([d for _b, _i, d, _w in self.car.got if d[:2] == b"\xFF\xC8"], "a wake-up would restart it")

    def test_haldex_checksum_read(self):
        """The whole job over this adapter: only these commands, and the car is woken at the end."""
        a = self.adapter()
        memory, usual, at = bytes([0xFA] + list(range(1, 64))), self.car.frame, [0]

        def frame(bus, can_id, data, wide):
            out = usual(bus, can_id, data, wide)
            if out is None or bus != "hs" or data[0] != 0x1A:
                return out
            if data[1] == 0x9C:
                at[0] = int.from_bytes(data[2:6], "big")
            answer = {0xC0: b"\xC6", 0x9C: b"\x9C", 0xB4: b"\xB1" + memory[at[0]:at[0] + 1]}[data[1]]
            return [(0x00C00021, (b"\x1A" + answer).ljust(8, b"\0"))]
        self.car.frame = frame
        res = operations.read_haldex_flash(a, on_status=self.said.append)
        self.assertEqual((res["data"], res["bailed"]), (memory, False))
        sent = [d[:2] for _b, _i, d, _w in self.car.got]
        self.assertEqual({d for d in sent if d[0] == 0x1A}, {b"\x1A\xC0", b"\x1A\x9C", b"\x1A\xB4"})
        first, last = sent.index(b"\x1A\xC0"), len(sent) - sent[::-1].index(b"\x1A\xB4")
        self.assertIn(b"\xFF\x86", sent[:first])
        self.assertNotIn(b"\xFF\xC8", sent[:last])
        self.assertIn(b"\xFF\xC8", sent[last:])

    def test_haldex_scan_only_asks(self):
        dem = {b"\xA6\x00\x02\x01": b"\x14", b"\xA6\x00\x06\x01": bytes(range(8)), b"\xA6\x00\x15\x01": b"\x12\x34"}
        a = self.adapter()
        self.car.modules["hs"][0x1A] = dem
        res = operations.sweep_haldex_ids(a, ids=[1, 2, 3, 6, 0x15], on_status=self.said.append)
        self.assertEqual([i for i, _raw, _label in res["found"]], [2, 6, 0x15])
        self.assertEqual((res["empty"], res["errors"], res["tried"]), ([1, 3], [], 5))
        self.assertEqual({(d[0] & 0xC0, d[1:4], d[5]) for _b, _i, d, _w in self.car.got if d[1] == 0x1A},
                         {(0xC0, b"\x1A\xA6\x00", 1)})

    def test_logging_follows_the_list(self):
        a = self.adapter()
        params = [LogParameter("rpm", 0x7FB1C4, 2, factor=0.25), LogParameter("load", 0x7FAAAA, 2)]
        for quick in (False, True):
            known = dataclasses.replace(a, count_answers=quick)
            session, seen, end = operations.logger_session(known, params, None, platform="P1"), [], time.monotonic() + 10
            session.run(on_values=seen.append, on_status=self.said.append, csv_control=lambda: None,
                        should_stop=lambda: len(seen) > 9 or time.monotonic() > end)
            self.assertGreater(len(seen), 9)
            self.assertEqual({tuple(v.values()) for v in seen}, {(0xB1C4 / 4, 0xAAAA)})
            self.assertFalse([s for s in self.said if "failed" in s])
        self.assertIn("CD7AA6F0000100002", self.elm.words)            # "two frames, then you're done"

    def test_only_the_module_that_was_asked_gets_through(self):
        a = self.adapter()
        with elm_j2534.ElmLibrary(a) as lib:
            _ch, can = p1.open_d2_channel(lib)
            for module, sub in ((0x7A, 0xF0), (0x7A, 0xF0), (0x50, 0xFB)):
                can.send(CanFrame(0xFFFFE, bytes([0xCB, module, 0xB9, sub, 0, 0, 0, 0]), extended=True))
                time.sleep(0.05)
                got = can.receive(100, 100)
                self.assertEqual({f.can_id for f in got if f.data[1:3] == bytes([module, 0xF9])}, {0x00800021})
            words = self.elm.words
            self.assertEqual(words.count("ATCF00800021"), 1)
            # A module that says nothing: next time we listen to everybody again.
            lib.bus._ids[0x7A, "d2"] = 0x123
            can.send(CanFrame(0xFFFFE, bytes.fromhex("CB7AB9F000000000"), extended=True))
            self.assertEqual(can.receive(10, 400), [])
            can.send(CanFrame(0xFFFFE, bytes.fromhex("CB7AB9F000000000"), extended=True))
            self.assertTrue(can.receive(10, 400))

    def test_watching_the_whole_bus(self):
        a = self.adapter()
        with elm_j2534.ElmLibrary(a) as lib:
            _ch, can = p1.open_d2_channel(lib, pass_all=True)
            self.assertEqual({f.can_id for f in can.receive(50, 500)}, {0x01A0600B, 0x00400067})
            self.assertEqual(self.car.got, [], "it only listens")
            can.send(CanFrame(0xFFFFE, bytes.fromhex("CB7AB9F000000000"), extended=True))
            time.sleep(0.1)
            self.assertEqual({f.can_id for f in can.receive(50, 500)}, {0x01A0600B, 0x00400067, 0x00800021})

    def test_obd_with_short_ids(self):
        a = self.adapter()
        self.car.obd = {(0x7E0, b"\2\1\0"): [(0x7E8, bytes.fromhex("064100FFFFFFFFAA"))]}
        with elm_j2534.ElmLibrary(a) as lib:
            ch = lib.connect(c.CAN, 0, 500000)
            ch.start_pass_filter([0, 0, 0, 0], [0, 0, 0, 0])
            ch.write(0x7E0, bytes.fromhex("0201000000000000"), extended=False)
            self.assertEqual(ch.read(timeout=500), [(0x7E8, bytes.fromhex("064100FFFFFFFFAA"))])
            ch.write(0x7E0, bytes.fromhex("020100"), extended=False)
            self.assertEqual(self.car.got[-1][2], bytes.fromhex("020100"), "short frames go out short")
            ch.disconnect()

    def test_what_it_cannot_do_is_said(self):
        a = self.adapter()
        with elm_j2534.ElmLibrary(a) as lib:
            with self.assertRaisesRegex(J2534Error, "only reaches pins 6 \\+ 14"):
                p1.open_ms_channel(lib)
            with self.assertRaisesRegex(J2534Error, "speed"):
                lib.connect(c.CAN, 0, 125000)
            ch, can = p1.open_d2_channel(lib)
            self.car.dead.add("hs")
            with self.assertRaisesRegex(J2534Error, "ignition"):
                can.send(CanFrame(0xFFFFE, bytes.fromhex("CB7AB9F000000000"), extended=True))
            ch.disconnect()
            p1.open_d2_channel(lib)

    def test_battery(self):
        a = self.adapter()
        self.assertIsNone(vbatt.read_once(a, open_if_idle=False))
        with mock.patch.object(elm_j2534.ElmBus, "VOLTS_S", 0.0):
            lib = shared.acquire(a)
            try:
                self.assertEqual(vbatt.read_once(a), 12.6)
                self.elm.volts = "11.0V"
                self.assertEqual(vbatt.read_once(a), 12.6, "it doesn't cut in")
                _ch, can = p1.open_d2_channel(lib)
                can.send(CanFrame(0xFFFFE, bytes.fromhex("CB7AB9F000000000"), extended=True))
                self.assertEqual(vbatt.read_once(a), 11.0)
            finally:
                shared.release(lib)

    def test_connection_drops(self):
        a = self.adapter()
        with elm_j2534.ElmLibrary(a) as lib:
            _ch, can = p1.open_d2_channel(lib)
            self.elm.link.drop()
            for do in (lambda: can.receive(1, 100),
                       lambda: can.send(CanFrame(0xFFFFE, bytes(8), extended=True))):
                with self.assertRaisesRegex(J2534Error, "dropped"):
                    do()

    def test_the_command_line_has_to_be_found(self):
        self.elm = PretendElm(car())
        with mock.patch.object(elm_j2534.ElmBus, "WORD_S", 0.2):
            with elm_j2534.ElmLibrary(adapter(self.elm, silent=2)) as lib:
                self.assertEqual(lib.bus.chip, "ELM327 v2.2")
            a = adapter(self.elm)
            with mock.patch.object(self.elm, "feed"), self.assertRaisesRegex(J2534Error, "like an OBD2 adapter"):
                elm_j2534.ElmLibrary(a).open()


@unittest.skipUnless(SIM, "needs a C compiler and POSIX pipes")
class Loader(Base):
    """NoDiCE's loader over one of these adapters (the real loader code, in a pretend ECU)."""

    def ecu(self, flash=None):
        ecu = SimEcu(flash or random_image())
        self.addCleanup(ecu.close)
        return ecu

    def read(self, regions, **how):
        self.image = random_image()
        a = self.adapter(car(self.ecu(self.image)), **how)
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "read.bin")
            fast_ops.fast_read(a, 0x7A, out, regions, on_status=self.said.append)
            with open(out, "rb") as fh:
                return fh.read()

    def test_read(self):
        got = self.read([(0x20000, 0x28000)])
        self.assertEqual(got[0x20000:0x28000], self.image[0x20000:0x28000])
        self.assertTrue(any("only reaches pins 6 + 14" in s for s in self.said), self.said)
        self.assertTrue(any("7A3400020000" in w for w in self.elm.words))

    def test_read_with_little_memory(self):
        for room in (37 + 1, 120):                           # 256 bytes just fit, then 768
            got = self.read([(0x20000, 0x23000)], room=room)
            self.assertEqual(got[0x20000:0x23000], self.image[0x20000:0x23000])

    def test_read_that_cannot_work_stops_and_wakes_the_car(self):
        with self.assertRaisesRegex(fl.TooFast, "can't keep up"):
            self.read([(0x20000, 0x21000)], room=20)
        self.assertEqual(self.car.got[-1][2][:2], b"\xFF\xC8")

    def test_flash(self):
        old = random_image()
        new = bytearray(old); new[0x50000:0x50100] = bytes(256)
        ecu = self.ecu(old)
        a = self.adapter(car(ecu), room=40)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tune.bin")
            with open(path, "wb") as fh:
                fh.write(new)
            fast_ops.fast_flash(a, 0x7A, path, on_status=self.said.append)
        self.assertEqual(ecu.flash(), bytes(new))


    @unittest.skipIf(SIM is None, "no C compiler here")
    def test_both_buses_sleep_and_wake(self):
        for dead in ((), ("ms",)):                           # a car, and an ECU alone on the bench
            image = random_image()
            the_car = car(self.ecu(image))
            the_car.dead.update(dead)
            a = dataclasses.replace(self.adapter(the_car, stn=STN), body_bus=True)
            with tempfile.TemporaryDirectory() as tmp:
                out = os.path.join(tmp, "read.bin")
                fast_ops.fast_read(a, 0x7A, out, [(0x20000, 0x21000)], on_status=self.said.append)
                with open(out, "rb") as fh:
                    self.assertEqual(fh.read()[0x20000:0x21000], image[0x20000:0x21000])
            for bus in {"hs", "ms"} - set(dead):
                told = [d[:2] for b, _i, d, _w in the_car.got if b == bus and d[0] == 0xFF]
                self.assertIn(b"\xFF\x86", told)
                self.assertEqual(told[-1], b"\xFF\xC8")


class VolvosWay(Base):
    """Volvo's loader and the TCU's: they say "wait" while they're being fed."""

    def feed(self, loader, write, **how):
        a = self.adapter(car(loader), **how)
        with elm_j2534.ElmLibrary(a) as lib:
            _ch, can = p1.open_d2_channel(lib)
            write(can)
        return bytes(loader.mem[i] for i in sorted(loader.mem))

    def test_it_waits_when_it_is_told_to(self):
        data = bytes(range(256)) * 5
        for how in ({}, {"stn": STN}):
            for module, write in ((0x7A, lambda can: bl.write_me9(can, 0x7A, [(0x20000, data)])),
                                  (0x6E, lambda can: bl.transfer_data(can, 0x6E, [(0x8000, data)]))):
                loader = VolvoLoader(module, slow=0.02)
                self.assertEqual(self.feed(loader, write, **how), data)
                self.assertTrue(loader.waits)
                self.assertEqual((loader.lost, loader.fullest), (0, 30))

    def test_a_quick_loader_never_has_to(self):
        loader = VolvoLoader()
        data = bytes(range(250)) * 4
        self.feed(loader, lambda can: bl.write_me9(can, 0x7A, [(0x20000, data)]))
        self.assertEqual(loader.waits, 0)
        sent = [w for w in self.elm.words if w.startswith("7AAE")]
        self.assertEqual(len(sent), len(data) // 6)
        self.assertLess(len(self.elm.words) - len(sent), 40, "nothing in between")
        self.assertNotIn("ATMA", self.elm.words[self.elm.words.index(sent[0]):self.elm.words.index(sent[-1])])

    def test_the_go_on_got_lost(self):
        loader, data = VolvoLoader(slow=0.004), bytes(range(256)) * 2
        say = loader._say
        loader._say = lambda *d: None if d == (0xA9, 0) else say(*d)
        with mock.patch.object(elm_j2534.ElmBus, "HOLD_S", 0.3):
            self.assertEqual(self.feed(loader, lambda can: bl.write_me9(can, 0x7A, [(0x20000, data)])), data)

    def test_refused(self):
        loader = VolvoLoader()
        send = loader.send
        loader.send = lambda f: loader._say(0xA9, 2) if 0xA9 <= f.data[1] <= 0xAE else send(f)
        with self.assertRaisesRegex(RuntimeError, "refused to write"):
            self.feed(loader, lambda can: bl.write_me9(can, 0x7A, [(0x20000, bytes(100))]))

    def test_whole_flash_with_volvos_loader(self):
        image = bytearray(b"\xFF" * 0x200000)
        image[0x20000:0x20900] = bytes(range(256)) * 9
        image[0x1D0000:0x1D0010] = b"NoDiCE was here!"
        loader = VolvoLoader(slow=0.002)
        a = self.adapter(car(loader))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bl, "ME9_VERIFY_STEP", 0x10000):
            path = os.path.join(tmp, "tune.bin")
            with open(path, "wb") as fh:
                fh.write(image)
            res = operations.flash_firmware(a, 0x7A, path, on_status=self.said.append, platform="P1")
        self.assertTrue(res["written"])
        self.assertEqual(loader.erased, [0x20000])
        self.assertEqual(bytes(loader.mem.get(i, 0xFF) for i in range(0x20000, 0x200000)), bytes(image[0x20000:]))
        self.assertEqual(self.car.got[-1][2][:2], b"\xFF\xC8")

    def test_reading_two_questions_at_once(self):
        loader = VolvoLoader()
        loader.mem = {0x20000 + i: b for i, b in enumerate(b"\0\xFF\x12NoDiCE\0")}
        got = []
        self.feed(loader, lambda can: got.append(bl._fast_block(can, 0x7A, 0x20000, 0x2000A)))
        self.assertEqual(got, [b"\0\xFF\x12NoDiCE\0"])


class OtherCars(Base):
    """UDS over one of these adapters."""

    def uds_car(self, **how):
        the_car = car()
        the_car.obd = {(0x7DF, b"\2\1\0"): [(0x7E8, bytes.fromhex("064100FFFFFFFFAA"))]}
        the_car.uds = UdsEcu(**how)
        return the_car

    def test_a_good_one_may_do_everything(self):
        r = self.measure(self.adapter(self.uds_car()), "P3")
        self.assertEqual((r["level"], r["why"], r["whole"], r["protocol"]), ("flash", [], True, "uds"), r)
        self.assertGreater(r["longest"], elm_test.LONG_ENOUGH)
        self.assertTrue(elm_test.fits(r, "SPA") and not elm_test.fits(r, "P1") and not elm_test.fits(None, "P1"))
        self.assertIn("  YES  Flashing", elm_test.report(r))
        self.assertEqual({a[0] for a in self.car.uds.asked}, {0x22}, "it only asks")

    def test_what_it_is_not_good_for(self):
        r = self.measure(self.adapter(self.uds_car(), room=6), "P3")
        self.assertEqual(r["level"], "log", r)
        self.assertIn("loses part of an answer", r["why"][0])

    def test_an_ecu_that_says_little(self):
        r = self.measure(self.adapter(self.uds_car(vins=1)), "P3")
        self.assertEqual((r["level"], r["longest"]), ("log", 2), r)
        self.assertIn("no answer long enough", r["why"][0])

    def test_a_platform_without_reading(self):
        r = self.measure(self.adapter(self.uds_car()), "Ford_S197")
        self.assertEqual(r["level"], "log", r)
        self.assertIn("can't do that on this platform yet", r["why"][0])

    def test_flash_is_refused_before_it_erases(self):
        # The UDS flash path isn't finished (no SBL load / valid-app check), so NoDiCE
        # must refuse it BEFORE any car traffic -- it must not erase an ECU it can't
        # finish writing. The download mechanics themselves are covered in test_isotp_uds.
        data = os.urandom(0x500)
        a = self.adapter(self.uds_car(block=8))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tune.bin")
            with open(path, "wb") as fh:
                fh.write(data)
            with self.assertRaisesRegex(ValueError, "isn't finished"):
                operations.flash_firmware(a, 0x10, path, on_status=self.said.append, platform="P3")
        self.assertFalse(self.car.uds.written, "nothing may be erased or written on a refused flash")

    def test_full_uds_flash_sequence_against_a_simulated_ecu(self):
        # The flash itself stays gated in flash_firmware; here we drive the built
        # sequence directly against the fake UDS ECU to prove it loads + starts the
        # SBL, erases + writes each chunk, and runs the valid-application check.
        a = self.adapter(self.uds_car(block=8))
        fw = os.urandom(0x300)
        sbl_data = b"\xAA" * 0x40
        body = (0x1000).to_bytes(4, "big") + len(sbl_data).to_bytes(4, "big") + sbl_data + b"\x00\x00"
        sbl_vbf = b"vbf_version = 2.6;\nheader {\n\tcall = 0x00001000;\n}\n" + body
        said = []
        with tempfile.TemporaryDirectory() as tmp:
            fwp = os.path.join(tmp, "tune.bin"); open(fwp, "wb").write(fw)
            sblp = os.path.join(tmp, "sbl.vbf"); open(sblp, "wb").write(sbl_vbf)
            operations._client_flash(a, "P3", 0x10, fwp, 0, p1.PINS_DEFAULT,
                                     said.append, lambda n: None, lambda: False,
                                     key_fn=lambda s: b"\0\0\0", sbl_path=sblp)
        asked = [bytes(x) for x in self.car.uds.asked]
        self.assertIn(b"\x31\x01\x03\x01", [x[:4] for x in asked], "started the bootloader (0301)")
        self.assertIn(b"\x31\x01\x03\x04", asked, "ran the valid-application check (0304)")
        self.assertTrue(any(x[:4] == b"\x31\x01\xFF\x00" for x in asked), "erased each chunk (FF00)")
        self.assertTrue(self.car.uds.written.startswith(sbl_data), "SBL loaded to RAM first")
        self.assertTrue(self.car.uds.written.endswith(fw), "then the firmware written")


STN = "STN2232 v5.10.3"


def two_buses():
    out = car()
    out.modules["ms"] = {0x51: {b"\xB9\xF0": b"30765015AA 5678", b"\xB0\x07\x01\xFF": b""}}
    out.chatter["ms"] = [(0x0217FFFC, bytes(range(8)))]
    return out


class BodyBus(Base):
    """An adapter with the ST commands: the body bus on pins 3+11 too."""

    def test_it_is_used_once_the_dash_answered(self):
        a = self.adapter(two_buses(), stn=STN)
        with elm_j2534.ElmLibrary(a) as lib:
            self.assertEqual(lib.bus.chip, "OBDLink MX+ r3.1, STN2232 v5.10.3")
            with self.assertRaisesRegex(J2534Error, "in its test"):
                p1.open_ms_channel(lib)
        r = self.measure(a)
        self.assertEqual((r["level"], r["body"]), ("flash", True), r)
        self.assertIn("  YES  Dash clock and other body modules", elm_test.report(r))
        self.assertIn("dash", elm_test.describe(r))
        self.assertEqual({d[2] for b, _i, d, _w in self.car.got if b == "ms"}, {0xB9}, "it only asks")
        self.assertFalse(a.hears_body_bus)
        a = dataclasses.replace(a, body_bus=True)
        self.assertTrue(a.hears_body_bus)
        self.assertEqual(operations.set_clock(a, on_status=self.said.append)["time_replies"][0][0], "ok")

    def test_no_dash_no_body_bus(self):
        for the_car in (car(), two_buses()):
            the_car.modules["ms"].clear()
            the_car.dead.update({"ms"} if not the_car.chatter["ms"] else ())
            r = self.measure(self.adapter(the_car, stn=STN))
            self.assertEqual((r["level"], r["body"]), ("flash", False), r)
            self.assertTrue(any("NO   Dash" in line for line in elm_test.report(r)))
        self.assertNotIn("body", self.measure(self.adapter()))

    def test_both_buses_get_their_turn(self):
        a = dataclasses.replace(self.adapter(two_buses(), stn=STN), body_bus=True)
        heard, end = set(), time.monotonic() + 15
        session = operations.BusSession(a)
        session.run(lambda batch: heard.update((b, i) for _t, b, way, i, _d, _e in batch if way == "RX"),
                    lambda: len(heard) >= 3 or time.monotonic() > end)
        self.assertEqual(heard, {("HS", 0x01A0600B), ("HS", 0x00400067), ("MS", 0x0217FFFC)})

    def test_other_speeds_on_the_engine_bus_only(self):
        a = dataclasses.replace(self.adapter(two_buses(), stn=STN), body_bus=True)
        with elm_j2534.ElmLibrary(a) as lib:
            ch = lib.connect(c.CAN, c.CAN_29BIT_ID, 250000)
            ch.disconnect()
            self.assertIn("ATTP9", self.elm.words)
            ch = lib.connect(c.CAN_PS, c.CAN_29BIT_ID, 500000)
            with self.assertRaisesRegex(J2534Error, "speed"):
                ch.set_config([(c.J1962_PINS, p1.PINS_3_11)])


@unittest.skipUnless(hasattr(os, "openpty"), "needs a pretend serial port")
class Usb(Base):
    """An adapter on a USB cable, through a real serial port of this PC."""

    def port(self, the_car=None, **how):
        """A pretend adapter on a serial port; self.pull_out() takes it away."""
        master, slave = os.openpty()
        self.car = the_car or car()
        self.elm = PretendElm(self.car, **how)
        gone, lock = threading.Event(), threading.Lock()

        def write(data):
            with lock:
                if not gone.is_set():
                    os.write(master, data)

        def work():
            while not gone.is_set():
                if select.select([master], [], [], 0.02)[0]:
                    data = os.read(master, 200)
                    for i in range(0, len(data), 20):
                        self.elm.feed(data[i:i + 20])
            with lock:
                os.close(master)
        thread = threading.Thread(target=work, daemon=True)

        def pull_out():
            gone.set()
            thread.join()
        self.elm.write, self.pull_out = write, pull_out
        thread.start()
        self.addCleanup(os.close, slave)
        self.addCleanup(pull_out)
        return ElmAdapter("elm-usb", os.ttyname(slave), "USB OBD2 adapter", serial="123")

    def test_it_works_like_the_others(self):
        a = self.port(two_buses(), stn=STN)
        r = self.measure(a)
        self.assertEqual((r["level"], r["body"]), ("flash", True), r)
        self.assertEqual(operations.read_identity(a, platform="P1")["vin"], VIN.decode())

    def test_something_else_on_that_port(self):
        a = self.port()
        self.elm.write = None
        with mock.patch.object(elm_link.ElmUsb, "ANSWER_S", 0.1):
            with self.assertRaisesRegex(J2534Error, "doesn't answer like an OBD2 adapter"):
                elm_j2534.ElmLibrary(a).open()

    def test_no_such_port(self):
        with self.assertRaisesRegex(J2534Error, "can't be opened"):
            elm_j2534.ElmLibrary(ElmAdapter("elm-usb", "/dev/nothing", "USB OBD2 adapter")).open()

    def test_pulled_out(self):
        a = self.port()
        with elm_j2534.ElmLibrary(a) as lib:
            self.pull_out()
            with self.assertRaisesRegex(J2534Error, "USB connection dropped"):
                for _ in range(50):
                    lib.bus.ask("ATI")


class UsbList(unittest.TestCase):

    def test_only_cables_that_may_be_one(self):
        def port(device, vid, serial=None):
            return types.SimpleNamespace(device=device, vid=vid, serial_number=serial)
        ports = [port("COM7", 0x1A86), port("COM1", None), port("COM3", 0x0403, "A1"), port("COM4", 0x046D)]
        with mock.patch("serial.tools.list_ports.comports", lambda: ports):
            found = elm_link.usb_adapters()
        self.assertEqual([(a.label, a.key) for a in found],
                         [("USB OBD2 adapter on COM3", "A1"), ("USB OBD2 adapter on COM7", "COM7")])

    def test_without_the_package(self):
        with mock.patch.dict(sys.modules, {"serial": None, "serial.tools": None}):
            self.assertEqual(elm_link.usb_adapters(), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_windows_parts(self):
        from serial import win32
        for name in ("GetCommState", "SetCommState", "SetCommMask", "EV_ERR", "EV_RXFLAG"):
            self.assertTrue(hasattr(win32, name), name)
        win32.DCB().EvtChar = b">"
        self.assertIsInstance(elm_link.usb_adapters(), list)


class CapabilityTest(Base):

    def test_a_perfect_one_may_do_everything(self):
        r = self.measure(self.adapter())
        self.assertEqual((r["level"], r["why"], r["wrong"]), ("flash", [], 0), r)
        self.assertEqual((r["longest"], r["whole"], r["count"]), (35, True, True))
        self.assertTrue(all(elm_test.allows(r, need) for need in elm_test.LEVELS))
        self.assertEqual(self.car.logger.list, [], "the ECU's list is empty again")
        # It only ever asks.
        self.assertEqual({d[2] for _b, _i, d, _w in self.car.got}, {0xB9, 0xAA, 0xA6})
        self.assertFalse(elm_test.slow(r, elm_test.TCU_BYTES, "listen"), r)

    def test_a_slow_one_may_do_everything_but_gets_a_warning(self):
        r = self.measure(self.adapter(lag=0.012))
        self.assertEqual((r["level"], r["why"]), ("flash", []), r)
        self.assertTrue(elm_test.allows(r, "flash"))
        self.assertTrue(elm_test.slow(r, elm_test.FLASH_BYTES, "fast"))
        self.assertIn("Slow with NoDiCE fast: about", elm_test.describe(r))
        self.assertIn("SLOW: a faster adapter", "\n".join(elm_test.report(r)))
        self.assertGreater(elm_test.read_minutes(r, 0x200000, True), 0)
        self.assertGreater(elm_test.read_minutes(r, 0x200000, False), 60 * 5)

    def test_what_counts_as_slow(self):
        for speed, way, nbytes, slow, time_text in (
                (100, "fast", elm_test.FLASH_BYTES, False, "45 minutes"), (99, "fast", elm_test.FLASH_BYTES, True, "46 minutes"),
                (42, "fast", elm_test.FLASH_BYTES, True, "1.8 hours"), (88, "listen", elm_test.FLASH_BYTES, False, "60 minutes"),
                (87, "listen", elm_test.FLASH_BYTES, True, "61 minutes"), (23, "listen", elm_test.TCU_BYTES, False, "59 minutes"),
                (22, "listen", elm_test.TCU_BYTES, True, "62 minutes")):
            with self.subTest(speed, way=way):
                r = {"sends": speed, "feeds": speed}
                self.assertEqual(elm_test.slow(r, nbytes, way), slow)
                self.assertEqual(elm_test.time_text(elm_test.flash_minutes(r, nbytes, way)), time_text)
        self.assertTrue(elm_test.slow({}, 1, "fast"), "not measured: warn")

    def test_one_lost_in_the_long_test_means_no_flashing(self):
        late, once = lambda: "long test, about" in (self.said or [""])[-1], [1]
        r = self.measure(self.adapter(loses=lambda n: bool(late() and once and once.pop())))
        self.assertEqual((r["level"], r["wrong"], r["long_asked"], r["long_wrong"]), ("read", 0, self.many, 1), r)
        self.assertIn("Flashing: 1 of", r["why"][0])
        self.assertIn("Flashing with NoDiCE fast only", elm_test.describe(r))
        report = "\n".join(elm_test.report(r))
        self.assertIn("YES  Flashing with NoDiCE fast", report)
        self.assertIn("NO   Flashing with Volvo's loader", report)
        r = self.measure(self.adapter(loses=lambda n: late()))              # stops when it's clear
        self.assertEqual((r["level"], r["long_wrong"]), ("read", elm_test.MAX_WRONG + 1), r)
        self.assertLess(r["long_asked"], 50)

    def test_the_long_test_can_be_stopped(self):
        r = self.measure(self.adapter(), should_stop=lambda: any("long test" in s for s in self.said))
        self.assertEqual((r["level"], r["why"]), ("read", ["The test didn't finish: you stopped it"]), r)

    def test_little_memory_means_logging_only(self):
        r = self.measure(self.adapter(room=20))
        self.assertEqual((r["level"], r["whole"]), ("log", False), r)
        self.assertIn("longer than its memory", r["why"][0])
        self.assertTrue(r["buffer_full"])

    def test_one_lost_answer_means_logging_only(self):
        r = self.measure(self.adapter(loses=lambda n: n == 90))
        self.assertEqual((r["level"], r["wrong"]), ("log", 1), r)

    def test_many_lost_answers_mean_nothing(self):
        with mock.patch.object(elm_test, "ASKS", 20):
            r = self.measure(self.adapter(loses=lambda n: n > 20 and n % 4 == 0))
        self.assertEqual(r["level"], "none", r)
        self.assertFalse(elm_test.allows(r, "log"))
        self.assertIn("lost or damaged", r["why"][0])

    def test_missing_commands(self):
        for word, want in (("ATCAF0", "none"), ("ATCP", "none"), ("ATCSM0", "log"), ("ATAL", "flash")):
            with self.subTest(word):
                r = self.measure(self.adapter(unknown=(word,)))
                self.assertEqual(r["level"], want, r)

    def test_without_the_shortcut(self):
        r = self.measure(self.adapter(digit=False))
        self.assertEqual((r["level"], r["count"]), ("flash", False), r)

    def test_an_ecu_that_takes_no_list(self):
        self.adapter(); self.car.long = False
        r = elm_test.run(adapter(self.elm), "P1")
        self.assertEqual(r["level"], "log")
        self.assertIn("no answer long enough", r["why"][0])

    def test_a_silent_car_says_nothing_about_the_adapter(self):
        a = self.adapter()
        self.car.modules["hs"] = {}
        with mock.patch.object(elm_test, "TRIES", 2), self.assertRaisesRegex(elm_test.NoAnswer, "ignition on"):
            self.measure(a)
        self.car.dead.add("hs")
        with mock.patch.object(elm_test, "TRIES", 1), self.assertRaisesRegex(elm_test.NoAnswer, "ignition on"):
            self.measure(a)

    def test_cut_short_keeps_what_was_proven(self):
        a = self.adapter()

        def say(text):
            if text.startswith("Checking how fast"):
                self.elm.link.drop()
        r = elm_test.run(a, "P1", on_status=say)
        self.assertEqual(r["level"], "log")
        self.assertIn("didn't finish", r["why"][0])
        with self.assertRaises(J2534Error):          # lost before anything was proven
            elm_test.run(a, "P1", on_status=lambda t: t.startswith("Asking 1") and self.elm.link.drop())
        with self.assertRaises(elm_test.Stopped):
            self.measure(a, should_stop=lambda: True)

    def test_results(self):
        self.assertIsNone(elm_test.level(None))
        self.assertIsNone(elm_test.level({"version": 0, "level": "flash"}))
        self.assertFalse(elm_test.allows({}, "log"))
        good = {"version": elm_test.VERSION, "level": "flash", "why": [], "chip": "x"}
        less = elm_test.lower(good, "log", "it lost frames")
        self.assertTrue(elm_test.allows(less, "log") and not elm_test.allows(less, "read"))
        self.assertIn("  Why: it lost frames.", elm_test.report(less))


def char(uuid, *props):
    return types.SimpleNamespace(uuid=BASE.format(uuid), properties=list(props))


class Finding(unittest.TestCase):
    NEAR = [("AA:BB:CC:DD:EE:01", "VEEPEAK", []), ("AA:BB:CC:DD:EE:02", "Headphones", []),
            ("AA:BB:CC:DD:EE:03", "WiC_14c19f44e349", [BASE.format("fff0")]), ("AA:BB:CC:DD:EE:04", "", []),
            ("AA:BB:CC:DD:EE:05", "Gadget", [BASE.format("fff0")])]

    def find(self, near, paired=()):
        with mock.patch.object(ble_http, "available", lambda: True), \
                mock.patch.object(ble_http, "nearby", lambda s: near), \
                mock.patch.object(elm_link, "paired", lambda: list(paired)), \
                mock.patch.object(wican_link, "_wifi_id", lambda h: None):
            return elm_link.find()

    def test_find(self):
        found, note = self.find(self.NEAR, [("AA:BB:CC:DD:EE:06", "OBDII"), ("AA:BB:CC:DD:EE:07", "Keyboard")])
        self.assertEqual([a.label for a in found],
                         ["WiCAN Pro E349 (Bluetooth)", "VEEPEAK EE01 (Bluetooth)", "Gadget EE05 (Bluetooth)",
                          "OBDII EE06 (Bluetooth, paired)"])
        self.assertEqual(note, "")
        for a in found:
            self.assertEqual(elm_link.from_saved(a.saved()), a)
        self.assertIsNone(elm_link.from_saved({}))

    def test_an_unknown_name_is_shown_when_nothing_else_is_there(self):
        found, _note = self.find(self.NEAR[1:2] + self.NEAR[3:4])
        self.assertEqual([a.title for a in found], ["Headphones"])

    def test_which_characteristics(self):
        info = types.SimpleNamespace(uuid=BASE.format("180a"), characteristics=[char("2a29", "read", "notify", "write")])
        odd = types.SimpleNamespace(uuid=BASE.format("ae00"),
                                    characteristics=[char("ae02", "notify"), char("ae01", "write-without-response")])
        veepeak = types.SimpleNamespace(uuid=BASE.format("fff0"),
                                        characteristics=[char("fff1", "notify"), char("fff2", "write")])
        got = [(a.uuid[4:8], b.uuid[4:8]) for a, b in elm_link.pairs([info, odd, veepeak])]
        self.assertEqual(got, [("fff1", "fff2"), ("ae02", "ae01")])

    def test_sizes_windows_expects(self):
        import ctypes
        self.assertEqual(ctypes.sizeof(elm_link._BtAddress), 30)
        self.assertEqual(ctypes.sizeof(elm_link._BtDevice), 64 + 248 * ctypes.sizeof(ctypes.c_wchar))

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_windows_parts(self):
        import socket
        self.assertIsInstance(elm_link.paired(), list)
        self.assertTrue(hasattr(socket, "AF_BLUETOOTH") and hasattr(socket, "BTPROTO_RFCOMM"))
        with self.assertRaisesRegex(ble_http.LinkError, "plugged in"):
            next(elm_link.ElmClassic("00:00:00:00:00:01").open_streams(None, None))


class Saved(unittest.TestCase):
    def test_adapter_is_a_key(self):
        a = ElmAdapter("elm-ble", "AA:BB:CC:DD:EE:01", "VEEPEAK")
        self.assertEqual({a: 1}[ElmAdapter("elm-ble", "AA:BB:CC:DD:EE:01", "VEEPEAK")], 1)


if __name__ == "__main__":
    unittest.main()
