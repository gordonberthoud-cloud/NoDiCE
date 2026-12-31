"""The P1 AW55 gearbox computer (TCU) against a pretend one: live values, read, flash, checksum."""

import os
import random
import shutil
import struct
import tempfile
import time
import types
import unittest
from unittest import mock

from nodice import fast_ops, operations
from nodice.can.frame import CanFrame
from nodice.logging_params import LogParameter, load_parameters, save_parameters
from nodice.platforms import p1, registry, tcu_aw55 as tcu, tcu_tf80
from nodice.protocols.d2 import bootloader as bl
from nodice.protocols.d2.framing import encode_request


def image(seed=1):
    """A 512 KB file with Saab-correct checksum."""
    return tcu.corrected(random.Random(seed).randbytes(tcu.IMAGE_SIZE))


class FakeTcu:
    """Running: answers A7 (up to `biggest` bytes at a time) and A5. After C0:
    its own bootloader, 9C / F8 / A8+n / B4, without any SBL."""

    LIVE = {0x0C: bytes([0, 0, 0xFF, 0xF6]), 0x01: bytes([0, 3]), 0x93: bytes([0x0A, 0x28]),
            0x06: b"\x01", 0x07: b"\x01", 0x20: b"\x01", 0x21: b"\x00", 0x22: b"\x00",
            0x15: bytes([0, 5, 0xFF, 0x9C]), 0xB2: bytes([2, 0]), 0xB3: bytes([1, 0]), 0xB4: bytes([0, 1])}

    def __init__(self, mem, biggest=1, live=None):
        self.mem, self.biggest = bytearray(mem), biggest
        self.live = dict(self.LIVE if live is None else live)
        self.queue, self.asked, self.sent = [], [], []
        self.boot, self.at, self.erased, self.fail_at = False, 0, [], None

    def _reply(self, *data):
        self.queue.append(bytes(data).ljust(8, b"\x00"))

    def send(self, frame, timeout_ms=200):
        d = bytes(frame.data)
        self.sent.append(d)
        if d[0] == tcu.TCM:
            return self._boot(d)
        if not d[0] & 0x80 or d[1] != tcu.TCM:
            return
        self.asked.append(d[2:])
        if d[2] == 0xA7:
            at, size = int.from_bytes(d[3:6], "big"), d[7]
            if self.fail_at is not None and at >= self.fail_at:
                return
            if size > self.biggest:
                return self._reply(0xCB, 0x7F, tcu.TCM, 0xA7, 0x12)
            self.queue += [f.data for f in encode_request(tcu.TCM, [0xE7], self.mem[at:at + size])]
        elif d[2] == 0xA5 and d[3] in self.live:
            self.queue += [f.data for f in encode_request(tcu.TCM, [0xE5, d[3]], self.live[d[3]])]

    def _boot(self, d):
        cmd, arg = d[1], int.from_bytes(d[2:6], "big")
        if cmd == 0xC0:
            self.boot = True
            self._reply(tcu.TCM, 0xC6)
        elif not self.boot:
            return
        elif cmd == 0x9C:
            self.at = arg
            self._reply(tcu.TCM, 0x9C, *d[2:6])
        elif cmd == 0xF8:
            lo, hi = next(b for b in tcu.FLASH_BLOCKS if b[0] == self.at)
            self.erased.append(lo)
            self.mem[lo:hi] = b"\xFF" * (hi - lo)
            self._reply(tcu.TCM, 0xF9, 0)
        elif 0xA9 <= cmd <= 0xAE:
            n = cmd - 0xA8
            assert self.at >= tcu.BOOT_END, "wrote the boot area"
            self.mem[self.at:self.at + n] = d[2:2 + n]
            self.at += n
        elif cmd == 0xB4:
            self._reply(tcu.TCM, 0xB1, bl.checksum8(bytes(self.mem), self.at, arg))

    def send_many(self, frames, timeout_ms=200):
        for f in frames:
            self.send(f)

    def receive_one(self, timeout_ms=1000):
        return CanFrame(1, self.queue.pop(0), extended=True) if self.queue else None

    def clear_rx(self):
        self.queue.clear()

    clear_tx = clear_rx


class WithTcu(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        # Only these two don't wait, and nothing is recorded: a Mock in time.sleep itself kept every
        # call of every other thread, until the 32-bit build ran out of memory.
        quick = types.SimpleNamespace(**dict(vars(time), sleep=lambda _s: None))
        for module in (operations, bl):
            p = mock.patch.object(module, "time", quick); p.start(); self.addCleanup(p.stop)
        for name in ("_new_recorder", "_sleep_buses", "_wake_buses"):
            p = mock.patch.object(operations, name, return_value=None); p.start(); self.addCleanup(p.stop)

    def connect(self, can):
        conn = mock.MagicMock()
        conn.__enter__.return_value = mock.Mock(can=can, ms_error=None)
        conn.__exit__.return_value = False
        p = mock.patch.object(operations, "D2Connection", return_value=conn)
        self.opened = p.start(); self.addCleanup(p.stop)
        return can

    def file(self, data, name="tcu.bin"):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def saved(self, path):
        with open(path, "rb") as fh:
            return fh.read()


class Checksum(unittest.TestCase):
    def test_saab_method(self):
        data = bytearray(tcu.IMAGE_SIZE)
        n = (0x7FFE0 - 0x70000) // 4 + 1
        self.assertEqual(tcu.checksum(data).calc, (n * 0xFFFFFFFF) & 0xFFFFFFFF)
        struct.pack_into(">I", data, 0x70010, 0x12345678)
        self.assertEqual(tcu.checksum(data).calc, (n * 0xFFFFFFFF - 0x12345678) & 0xFFFFFFFF)
        before = tcu.checksum(data).calc
        data[0x7FFE0:0x7FFFC] = b"\x55" * 28           # the table itself isn't counted...
        self.assertEqual(tcu.checksum(data).calc, before)
        data[0x7FFFC] = 1                              # ...except its last word
        self.assertNotEqual(tcu.checksum(data).calc, before)

    def test_correcting_changes_only_the_checksum(self):
        data = random.Random(3).randbytes(tcu.IMAGE_SIZE)
        fixed = tcu.corrected(data)
        self.assertFalse(tcu.checksum(data).ok)
        self.assertTrue(tcu.checksum(fixed).ok)
        self.assertEqual(fixed[:0x7FFF4] + fixed[0x7FFF8:], data[:0x7FFF4] + data[0x7FFF8:])


class Read(WithTcu):
    def read(self, can, regions, **kw):
        self.connect(can)
        self.said = []
        return operations.read_tcu(None, regions, os.path.join(self.dir, "out.bin"),
                                   on_status=self.said.append, **kw)

    def test_one_byte_at_a_time_like_the_old_tool(self):
        mem = image()
        res = self.read(FakeTcu(mem, biggest=1), [(0x8000, 0x8100)])
        self.assertTrue(res["complete"])
        self.assertEqual(self.saved(res["path"]), mem[0x8000:0x8100])

    def test_bigger_pieces_once_proven(self):
        for biggest in (5, 16, 64):
            can = FakeTcu(image(), biggest=biggest)
            res = self.read(can, [(0x8000, 0x8203)])
            self.assertEqual(self.saved(res["path"]), can.mem[0x8000:0x8203])
            self.assertEqual(max(a[5] for a in can.asked if a[0] == 0xA7 and a[5] <= biggest), biggest)
            self.assertLess(len(can.asked), 64 + 4 + 0x203 // biggest + 2)

    def test_wrong_bigger_pieces_are_not_used(self):
        class Liar(FakeTcu):
            def send(self, frame, timeout_ms=200):
                super().send(frame)
                if frame.data[2] == 0xA7 and frame.data[7] > 1:
                    self.clear_rx()
                    self.queue += [f.data for f in encode_request(tcu.TCM, [0xE7], b"\x00" * frame.data[7])]
        can = Liar(image(), biggest=64)
        res = self.read(can, [(0x8000, 0x8200)])
        self.assertEqual(self.saved(res["path"]), can.mem[0x8000:0x8200])

    def test_whole_file_layout_and_no_bootloader(self):
        can = FakeTcu(image(), biggest=64)
        res = self.read(can, [tcu.WHOLE], image_size=tcu.IMAGE_SIZE)
        self.assertEqual(self.saved(res["path"]), bytes(can.mem))
        self.assertEqual({a[0] for a in can.asked}, {0xA7})
        self.assertFalse(operations._sleep_buses.called)

    def test_stopped_and_failed_reads_keep_what_they_got_under_another_name(self):
        can = FakeTcu(image(), biggest=64)
        res = self.read(can, [tcu.WHOLE], image_size=tcu.IMAGE_SIZE, should_stop=lambda: len(can.asked) > 100)
        self.assertFalse(res["complete"])
        self.assertTrue(res["path"].endswith("out_INCOMPLETE.bin"))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "out.bin")))
        os.remove(res["path"])
        can = FakeTcu(image(), biggest=64); can.fail_at = 0x1000
        with self.assertRaisesRegex(RuntimeError, "0x1000"):
            self.read(can, [tcu.WHOLE], image_size=tcu.IMAGE_SIZE)
        got = self.saved(res["path"])
        self.assertEqual(got, bytes(can.mem[:0x1000]) + b"\xFF" * (tcu.IMAGE_SIZE - 0x1000))

    def test_dump_regions_never_starts_a_bootloader_on_the_tcu(self):
        can = self.connect(FakeTcu(image()))
        operations.dump_regions(None, tcu.TCM, [(0x8000, 0x8010)], os.path.join(self.dir, "a.bin"), platform="P1")
        self.assertFalse(can.boot)

    def test_refused_on_non_d2_platforms(self):
        with self.assertRaisesRegex(ValueError, "gearbox"):
            self.read(FakeTcu(b""), [(0x8000, 0x8010)], platform="P3")
        self.assertFalse(self.opened.called)


class Flash(WithTcu):
    def test_whole_flash_leaves_the_boot_area_alone(self):
        old, new = image(1), image(2)
        can = self.connect(FakeTcu(old))
        res = operations.flash_firmware(None, tcu.TCM, self.file(new), platform="P1")
        self.assertEqual(res["bytes"], 0x78000)
        self.assertEqual(can.erased, [a for a, _ in tcu.FLASH_BLOCKS])
        self.assertEqual(bytes(can.mem[:0x8000]), old[:0x8000])
        self.assertEqual(bytes(can.mem[0x8000:]), new[0x8000:])
        self.assertTrue(operations._wake_buses.called)

    def test_a_bad_write_is_noticed(self):
        can = self.connect(FakeTcu(image(1)))
        with mock.patch.object(bl, "checksum8", side_effect=[1] + [2] * 50):
            with self.assertRaises(RuntimeError):
                operations.flash_firmware(None, tcu.TCM, self.file(image(2)), platform="P1")
        self.assertTrue(operations._wake_buses.called)
        self.assertTrue(can.boot)

    def test_files_that_are_refused_before_any_traffic(self):
        self.connect(FakeTcu(image()))
        good = image()
        cases = [
            (dict(firmware_path=self.file(good[:0x40000], "half.bin")), "512 KB"),
            (dict(firmware_path=self.file(good * 4, "ecu.bin")), "512 KB"),
            (dict(firmware_path=self.file(good), base_address=0x8000), "512 KB"),
            (dict(firmware_path=self.file(good), start=0x10000), "whole"),
            (dict(firmware_path=self.file(good[:0x70000] + b"\xFF" * 0x10000, "stopped.bin")), "empty"),
            (dict(firmware_path=self.file(good), out_backup_path="x"), "Read the TCU first"),
        ]
        for kw, why in cases:
            with self.assertRaisesRegex(ValueError, why):
                operations.flash_firmware(None, tcu.TCM, platform="P1", **kw)
        # Flashing the gearbox is P1-only: refused on EVERY other platform before
        # any car traffic -- the non-D2 cars have no gearbox support, and P2/P2_250/P80
        # can only READ it (they may carry a TF-80SC, whose flash isn't built).
        for plat in registry.PLATFORMS:
            if plat != "P1":
                with self.assertRaisesRegex(ValueError, "gearbox"):
                    operations.flash_firmware(None, tcu.TCM, self.file(good), platform=plat)
        self.assertFalse(self.opened.called)

    def test_gearbox_flash_is_p1_only_but_read_is_not(self):
        self.connect(FakeTcu(image(), biggest=16))
        for plat in ("P2", "P2_250", "P80"):
            with self.assertRaisesRegex(ValueError, "only FLASH the P1"):
                operations.flash_firmware(None, tcu.TCM, self.file(image()), platform=plat)
        self.assertFalse(self.opened.called, "flash must be refused before any car traffic")
        # but reading the gearbox IS allowed on those platforms
        res = operations.read_tcu(None, [(0x8000, 0x8040)], os.path.join(self.dir, "r.bin"), platform="P2")
        self.assertEqual(res["bytes"], 0x40)

    def test_the_engine_ecus_loaders_are_refused(self):
        with self.assertRaisesRegex(ValueError, "engine ECU"):
            operations.flash_plan(tcu.TCM, self.file(image()), sbl_path=p1.ME9_SBL_PATH)
        for job in (fast_ops.fast_read, fast_ops.fast_flash):
            with self.assertRaisesRegex(ValueError, "engine ECU"):
                job(None, tcu.TCM, self.file(image() * 4, "big.bin"), *([[(0, 0x100)]] if job is fast_ops.fast_read else []))

    def test_vbf_below_the_boot_end_is_refused(self):
        fw = mock.Mock(source="vbf", chunks=[(0x4000, b"\x01" * 0x7C000)])
        with self.assertRaisesRegex(ValueError, "outside"):
            tcu.flash_chunks(fw)
        fw = mock.Mock(source="vbf", chunks=[(0x8000, image()[0x8000:])])
        self.assertEqual([a for a, _ in tcu.flash_chunks(fw)], [a for a, _ in tcu.FLASH_BLOCKS])


class Live(WithTcu):
    def session(self, can, names=None):
        self.connect(can)
        params = [p for p in tcu.log_parameters() if names is None or p.name in names]
        self.said = []
        s = operations.logger_session(None, params, p1.PINS_DEFAULT, "P1", self.said.append)
        self.assertIsInstance(s, operations.TcuLoggerSession)
        s._register(can)
        return s

    @staticmethod
    def values(s, can):
        out = {}
        for p, raw in zip(s.parameters, s._poll(can)):
            out[p.name] = p.native_value(raw)
        return out

    def test_values(self):
        can = FakeTcu(b"")
        got = self.values(self.session(can), can)
        self.assertEqual(got["TCU fluid temperature"], -10)
        self.assertEqual(got["TCU selector"], 3)
        self.assertEqual(got["TCU gear"], 1)
        self.assertAlmostEqual(got["TCU gear ratio"], 2.6)
        self.assertEqual(got["TCU engine torque"], -100)
        self.assertEqual(got["TCU torque reduction"], 5)
        self.assertEqual(got["TCU line pressure solenoid SLT"], 512)
        self.assertEqual({a[0] for a in can.asked}, {0xA5})

    def test_reverse_and_mid_shift(self):
        can = FakeTcu(b"")
        s = self.session(can, ["TCU gear"])
        can.live.update({0x06: b"\0", 0x07: b"\0", 0x20: b"\1", 0x21: b"\0", 0x22: b"\1"})
        self.assertEqual(self.values(s, can)["TCU gear"], -1)
        can.live[0x06] = b"\1"                         # not a known gear: keep the last one
        self.assertEqual(self.values(s, can)["TCU gear"], -1)

    def test_each_value_once_per_round_and_temperature_once_a_second(self):
        can = FakeTcu(b"")
        s = self.session(can)
        s._poll(can); can.asked.clear(); s._poll(can)
        ids = [a[1] for a in can.asked]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn(0x0C, ids)

    def test_unknown_values_are_dropped_not_fatal(self):
        live = dict(FakeTcu.LIVE); del live[0x22], live[0x93]
        can = FakeTcu(b"", live=live)
        s = self.session(can)
        names = [p.name for p in s.parameters]
        self.assertNotIn("TCU gear", names); self.assertNotIn("TCU gear ratio", names)
        self.assertIn("TCU selector", names)
        self.assertIn("TCU gear ratio", self.said[0])

    def test_no_tcu_says_so(self):
        with self.assertRaisesRegex(RuntimeError, "automatic"):
            self.session(FakeTcu(b"", live={}))

    def test_saved_setup_keeps_them_tcu_channels(self):
        path = os.path.join(self.dir, "a.ecu")
        save_parameters(path, tcu.log_parameters())
        self.assertEqual({p.kind for p in load_parameters(path)}, {"tcu"})
        ram = [LogParameter(name="rpm", addr=0x7FB1C4)]
        self.assertNotIsInstance(operations.logger_session(None, ram, p1.PINS_DEFAULT, "P1"),
                                 operations.TcuLoggerSession)


class LongReplies(unittest.TestCase):
    def test_a_reply_of_many_frames_keeps_every_byte(self):
        """The middle frames' nibble is a counter, not a length."""
        from nodice.protocols.d2 import request
        for n in range(1, 90):
            can = FakeTcu(b"")
            can.send = lambda f, t=0: None
            can.queue = [f.data for f in encode_request(0x7A, [0xEE, 0x11], bytes(range(n)))]
            self.assertEqual(request.process(can, 0x7A, [0xAE, 0x11], trim=True), bytes(range(n)))


class FakeTf80:
    """A pretend Aisin TF-80SC: answers the old tool's B4 21 34 read (4-byte
    big-endian address, one byte at a time), reassembling the two-frame request.
    Address 0 can't be read, like the real TCU."""

    def __init__(self, mem):
        self.mem = bytearray(mem)
        self.queue, self.asked, self._buf = [], [], bytearray()

    def send(self, frame, timeout_ms=200):
        d = bytes(frame.data)
        prefix = d[0]
        if prefix & 0x80:                       # first frame of a request
            self._buf = bytearray()
        valid = (prefix & 0x0F) - 8 if prefix & 0xC0 else 7
        self._buf += d[1:1 + max(0, valid)]
        if not prefix & 0x40:                   # wait for the last frame
            return
        logical = bytes(self._buf)              # [ecu, B4, 21, 34, a3, a2, a1, a0, size]
        if len(logical) < 9 or logical[1:4] != bytes(tcu_tf80.READ_CMD):
            return
        addr, size = int.from_bytes(logical[4:8], "big"), logical[8]
        self.asked.append(addr)
        if addr == 0:                           # the TF-80SC refuses address 0
            return
        self.queue += [f.data for f in encode_request(tcu.TCM, [0xF4, 0x21, 0x34],
                                                       self.mem[addr:addr + size])]

    def send_many(self, frames, timeout_ms=200):
        for f in frames:
            self.send(f)

    def receive_one(self, timeout_ms=1000):
        return CanFrame(1, self.queue.pop(0), extended=True) if self.queue else None

    def clear_rx(self):
        self.queue.clear()

    clear_tx = clear_rx


class Tf80Read(WithTcu):
    def read(self, can, regions, platform="P2", **kw):
        self.connect(can)
        self.said = []
        return operations.read_tcu(None, regions, os.path.join(self.dir, "out.bin"),
                                   on_status=self.said.append, platform=platform, gearbox="tf80", **kw)

    def test_reads_one_byte_at_a_time_with_the_b4_command(self):
        mem = random.Random(5).randbytes(0x200)
        res = self.read(FakeTf80(mem), [(0x100, 0x180)])
        self.assertTrue(res["complete"])
        self.assertEqual(self.saved(res["path"]), mem[0x100:0x180])

    def test_address_zero_is_stored_as_zero_and_never_asked(self):
        mem = bytearray(random.Random(6).randbytes(0x40)); mem[0] = 0xAB
        can = FakeTf80(mem)
        res = self.read(can, [(0, 0x10)])
        got = self.saved(res["path"])
        self.assertEqual(got[0], 0)                 # stored 0, not the real 0xAB
        self.assertEqual(got[1:], mem[1:0x10])
        self.assertNotIn(0, can.asked)              # never asked the TCU for address 0

    def test_p3_and_other_non_d2_platforms_are_refused(self):
        with self.assertRaisesRegex(ValueError, "gearbox"):
            operations.read_tcu(None, [(0, 1)], os.path.join(self.dir, "x.bin"),
                                 platform="P3", gearbox="tf80")

    def test_request_builder_matches_the_old_tool(self):
        # createReadTCMTF80DataByAddr: B4 21 34 + 4-byte BE address + size.
        self.assertEqual(tcu_tf80.read_request(0x01C9_1E40, 1),
                         ([0xB4, 0x21, 0x34], [0x01, 0xC9, 0x1E, 0x40, 1]))


class Listed(unittest.TestCase):
    def test_dtc_page_and_capability(self):
        self.assertIn(tcu.MODULE, registry.dtc_modules("P1"))
        # The gearbox (TCU) is now offered on every Volvo D2 platform, not just P1.
        self.assertEqual([p for p in registry.PLATFORMS if registry.has_cap(p, "tcu")],
                         ["P1", "P2", "P2_250", "P80"])


if __name__ == "__main__":
    unittest.main()
