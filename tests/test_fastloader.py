"""NoDiCE fast loader: the REAL loader code against a pretend ECU.

These build firmware/fastloader's PC simulator (needs a C compiler, so they
are skipped on the Windows build machine; a Linux job runs them).
"""

import os
import random
import unittest
from unittest import mock

from nodice import fastloader as fl
from nodice import fast_ops
from nodice import wican

from tests.fastloader_sim import SimEcu, FakeConn, PowerCut, build_sim

SIM = build_sim()          # None on Windows / without a C compiler (then these are skipped)
MARKER = 0x1FFFFC


def make_image(seed=1):
    rnd = random.Random(seed)
    img = bytearray(rnd.getrandbits(8) for _ in range(0x200000))
    img[0x1C0000:0x1C8000] = b"\xFF" * 0x8000           # some blank space
    img[MARKER:MARKER + 4] = b"\x12\x34\x56\x78"           # 'software valid'
    return bytes(img)


def make_eeprom():
    """1 KB laid out like a real one: 32-byte blocks, checksum last; 12 unused."""
    out = bytearray()
    for i in range(20):
        body = bytes([i + 1, 1]) + random.Random(i).randbytes(28)
        out += body + ((0xFFFF - i - sum(body)) & 0xFFFF).to_bytes(2, "big")
    return bytes(out) + bytes(0x400 - len(out))


@unittest.skipIf(SIM is None, "the pretend ECU needs Linux/macOS and a C compiler")
class LoaderProtocolTest(unittest.TestCase):
    """Drive the loader directly (no PBL step)."""

    def start(self, flash=None, env=None, drop_rx=None):
        ecu = SimEcu(flash, env, drop_rx)
        self.addCleanup(ecu.close)
        ecu._pbl(bytes([0x7A, 0x9C, 0x00, 0x7F, 0x81, 0xD0, 0, 0]))
        ecu._pbl(bytes([0x7A, 0xA9, 0, 0, 0, 0, 0, 0]))
        ecu._pbl(bytes([0x7A, 0x9C, 0x00, 0x7F, 0x81, 0xD0, 0, 0]))
        ecu.rx.clear()
        ecu._pbl(bytes([0x7A, 0xA0, 0, 0, 0, 0, 0, 0]))
        first = ecu.receive_one(2000)
        self.assertEqual(bytes(first.data[:2]), b"\x7A\xA0")     # echoes the jump like Volvo's
        return ecu, fl.FastLoader(ecu)

    def test_hello_ident_peek(self):
        ecu, loader = self.start()
        info = loader.hello()
        self.assertEqual(info["version"], wican.LOADER_VERSION)   # the WiCAN job checks it
        self.assertEqual(info["flash_type"], 4)
        self.assertEqual(loader.ident(), {"manufacturer": 0x20, "device": 0x8835, "flash_type": 4})
        self.assertEqual(loader.peek(fl.PBL_TABLE + 4), MARKER)

    def test_read_whole_flash_matches(self):
        img = make_image()
        ecu, loader = self.start(img)
        self.assertEqual(loader.read(0, 0x200000), img)
        self.assertEqual(loader.crc(0x20000, 0x10000), fl.crc32(img[0x20000:0x30000]))

    def test_read_resends_lost_frames(self):
        img = make_image(2)
        ecu, loader = self.start(img, drop_rx={500, 1500, 1501, 2400})
        self.assertEqual(loader.read(0x40000, 0x8000), img[0x40000:0x48000])
        self.assertGreaterEqual(loader.resends, 3)

    def test_read_refuses_unmapped(self):
        ecu, loader = self.start()
        with self.assertRaises(fl.FastLoaderError):
            loader.read(0x300000, 0x100)

    def test_eeprom_addresses_are_for_reading_one_kilobyte_only(self):
        ecu, loader = self.start()
        with self.assertRaises(fl.FastLoaderError):
            loader.read(fl.EE_BASE + 0x300, 0x200)           # past the end
        with self.assertRaises(fl.FastLoaderError):
            loader.crc(fl.EE_BASE, 0x100)
        with self.assertRaises(fl.FastLoaderError):
            loader.write(fl.EE_BASE, bytes(0x100))
        with self.assertRaises(fl.FastLoaderError):
            loader.erase(fl.EE_BASE)

    def test_erase_and_write_with_reordered_and_dropped_frames(self):
        img = make_image(3)
        ecu, loader = self.start(img, env={"SIM_REORDER": "1", "SIM_DROP": "300"})
        new = bytes(random.Random(9).getrandbits(8) for _ in range(0x10000))
        self.assertTrue(loader.erase(0x150000))
        loader.write(0x150000, new)
        self.assertEqual(loader.read(0x150000, 0x10000), new)
        self.assertGreaterEqual(loader.resends, 1)
        # The 'software valid' marker was cleared before the first erase.
        self.assertEqual(loader.peek(MARKER), 0)

    def test_lost_block_end_is_recovered(self):
        self._lose(588)        # frame 1 = C_WRITE, 2..587 = data, 588 = the block's CRC frame

    def test_lost_last_data_frame_is_recovered(self):
        self._lose(587)

    def _lose(self, which):
        img = bytearray(make_image(10))
        img[0x70000:0x80000] = b"\xFF" * 0x10000
        ecu, loader = self.start(bytes(img), env={"SIM_DROP": str(which)})
        loader.block_timeout_ms = 500
        data = bytes(random.Random(4).getrandbits(8) for _ in range(0x2000))
        loader.write(0x70000, data)
        self.assertEqual(loader.read(0x70000, 0x2000), data)
        self.assertEqual(loader.resends, 1)

    def test_lost_written_answer_is_recovered(self):
        # The loader HAS the block; sending it again would write it one place on.
        # Its answers here: 0 = started, 1 = write mode, 2 and 3 = the two blocks.
        data = bytes(random.Random(4).getrandbits(8) for _ in range(0x2000))
        for lost in (2, 3):
            with self.subTest(answer=lost):
                img = bytearray(make_image(10))
                img[0x70000:0x80000] = b"\xFF" * 0x10000
                ecu, loader = self.start(bytes(img), drop_rx={lost})
                loader.block_timeout_ms = 500
                loader.write(0x70000, data)
                self.assertEqual(loader.read(0x70000, 0x3000), data + b"\xFF" * 0x1000)
                self.assertEqual(loader.resends, 0)

    def test_write_needs_erase_is_refused(self):
        img = make_image(4)
        ecu, loader = self.start(img)
        with self.assertRaises(fl.FastLoaderError) as cm:
            loader.write(0x30000, b"\xFF" * 0x100)
        self.assertIn("needs erasing", str(cm.exception))

    def test_boot_area_locked_until_unlocked(self):
        img = make_image(5)
        ecu, loader = self.start(img)
        for addr in (0x0, 0x10000, 0x90000):
            with self.assertRaises(fl.FastLoaderError) as cm:
                loader.erase(addr)
            self.assertIn("boot area", str(cm.exception))
        loader.unlock_boot()
        self.assertTrue(loader.erase(0x2000))
        self.assertEqual(loader.read(0x2000, 0x2000), b"\xFF" * 0x2000)

    def test_erase_must_be_block_aligned(self):
        ecu, loader = self.start(make_image(6))
        with self.assertRaises(fl.FastLoaderError) as cm:
            loader.erase(0x21000)
        self.assertIn("boundary", str(cm.exception))

    def test_program_failure_reported(self):
        img = bytearray(make_image(7))
        img[0x60000:0x70000] = b"\xFF" * 0x10000
        ecu, loader = self.start(bytes(img), env={"SIM_FAIL_PROGRAM": str(0x60010)})
        with self.assertRaises(fl.FastLoaderError) as cm:
            loader.write(0x60000, b"\x00" * 0x100)
        self.assertIn("program failure", str(cm.exception))
        self.assertIn("0x60010", str(cm.exception))

    def test_erase_keepalive_on_slow_erase(self):
        ecu, loader = self.start(make_image(8), env={"SIM_ERASE_MS": "1700"})
        self.assertTrue(loader.erase(0x40000, quiet_ms=1200))


class PlanTest(unittest.TestCase):
    def test_blocks(self):
        blocks = fl.flash_blocks()
        self.assertEqual(len(blocks), 8 + 31)
        self.assertEqual(blocks[0], (0, 0x2000))
        self.assertEqual(blocks[8], (0x10000, 0x20000))
        self.assertEqual(blocks[-1], (0x1F0000, 0x200000))
        self.assertTrue(fl.is_protected(0x10000, 0x20000))
        self.assertTrue(fl.is_protected(0x90000, 0xA0000))
        self.assertFalse(fl.is_protected(0x20000, 0x30000))

    def test_plan_block(self):
        old = bytes(range(256)) * 256
        same = fl.plan_block(0x20000, 0x30000, old, fl.crc32(old), old)
        self.assertEqual(same.action, "skip")
        cleared = bytearray(old)
        cleared[0x1234] &= 0x0F                       # only 1 -> 0
        p = fl.plan_block(0x20000, 0x30000, bytes(cleared), 0, old)
        self.assertEqual(p.action, "program")
        self.assertEqual(p.writes, [(0x21200, bytes(cleared[0x1200:0x1300]))])
        flipped = bytearray(old)
        flipped[0x10] = 0xFF
        e = fl.plan_block(0x20000, 0x30000, bytes(flipped), 0, old)
        self.assertEqual(e.action, "erase")

    def test_marker_block_goes_last(self):
        img = make_image()
        steps = [fl.FlashStep(0x1F0000, 0x200000, "skip", []),
                 fl.FlashStep(0x40000, 0x50000, "erase", [(0x40000, b"\0" * 256)])]
        out = fl.finalize_plan(steps, img, MARKER, 0x1EFFFC)
        self.assertEqual([s.lo for s in out if s.action != "skip"], [0x40000, 0x1F0000])
        self.assertEqual(out[-1].action, "erase")


@unittest.skipIf(SIM is None, "the pretend ECU needs Linux/macOS and a C compiler")
class JobsTest(unittest.TestCase):
    """The whole Read / Flash jobs, PBL upload included."""

    def run_job(self, ecu, fn, *args, **kw):
        log = []
        with mock.patch.object(fast_ops, "D2Connection", lambda *a, **k: FakeConn(ecu)), \
                mock.patch.object(fast_ops, "_new_recorder", lambda *a, **k: None), \
                mock.patch("nodice.protocols.d2.bootloader.fall_asleep", lambda *a, **k: None):
            out = fn(None, 0x7A, *args, on_status=log.append, **kw)
        return out, log

    def eeprom_ecu(self, contents=None, **env):
        img = make_image(12)
        ecu = SimEcu(img, env=env)
        self.addCleanup(ecu.close)
        cmf = os.path.join(ecu.tmp, "cmf.bin")
        with open(cmf, "wb") as fh:
            fh.write(img[:0x80000])                   # 0x400000 shows the main flash, like the real ECU
        ecu.env["SIM_CMF"] = cmf
        if contents is not None:
            ecu.env["SIM_EEPROM"] = os.path.join(ecu.tmp, "chip.bin")
            with open(ecu.env["SIM_EEPROM"], "wb") as fh:
                fh.write(contents)
        return ecu, os.path.join(ecu.tmp, "eeprom.bin")

    def test_eeprom_read_job(self):
        want = make_eeprom()
        for immr, select in (("0x36000802", 0), ("0x35000802", 2), ("0x35010802", 0)):
            ecu, path = self.eeprom_ecu(want, SIM_IMMR=immr)
            n, log = self.run_job(ecu, fast_ops.fast_read_eeprom, path)
            self.assertEqual(n, 0x400)
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), want)
            text = "\n".join(log)
            self.assertIn(f"chip select {select}", text)
            self.assertIn("20 of its blocks have a right checksum", text)
            self.assertIn(b"\xFF\xC8", b"".join(d[:2] for d in ecu.sent))   # woke the buses

    def test_eeprom_with_unknown_contents_is_saved_with_a_warning(self):
        want = random.Random(5).randbytes(0x400)
        ecu, path = self.eeprom_ecu(want)
        n, log = self.run_job(ecu, fast_ops.fast_read_eeprom, path)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), want)
        self.assertIn("WARNING", "\n".join(log))

    def test_eeprom_chip_that_does_not_answer_saves_nothing(self):
        for env, words in (({}, "didn't answer"), ({"SIM_SPI_STUCK": "1"}, "never finished")):
            ecu, path = self.eeprom_ecu(None, **env)
            with self.assertRaisesRegex(fl.FastLoaderError, words):
                self.run_job(ecu, fast_ops.fast_read_eeprom, path)
            self.assertFalse(os.path.exists(path))
            self.assertIn(b"\xFF\xC8", b"".join(d[:2] for d in ecu.sent))

    def test_fast_read_job(self):
        img = make_image(11)
        ecu = SimEcu(img)
        self.addCleanup(ecu.close)
        path = os.path.join(ecu.tmp, "read.bin")
        n, log = self.run_job(ecu, fast_ops.fast_read, path)
        self.assertEqual(n, 0x200000)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), img)                # boot + 0x90000 included
        self.assertEqual(ecu.uploaded, fl.load_image())     # exactly the built loader
        self.assertEqual(ecu.upload_at, fl.LOADER_ADDRESS)
        self.assertIn(b"\xFF\xC8", b"".join(d[:2] for d in ecu.sent))   # woke the buses
        ecu.flash()                                          # the loader reset the ECU

    def flash_job(self, old, new, env=None, **kw):
        ecu = SimEcu(old, env=dict({"SIM_REORDER": "1"}, **(env or {})))
        self.addCleanup(ecu.close)
        path = os.path.join(ecu.tmp, "new.bin")
        with open(path, "wb") as fh:
            fh.write(new + b"\0" * 1056)                     # a .bdc-style trailer is ignored
        result, log = self.run_job(ecu, fast_ops.fast_flash, path, **kw)
        return result, log, ecu.flash()

    def test_smart_flash_map_change(self):
        old = make_image(12)
        new = bytearray(old)
        new[0x1C9000:0x1C9010] = b"\x01" * 16                # a map edit
        new[0x0A0010:0x0A0014] = b"\xAA\xBB\xCC\xDD"        # its checksum
        new[0x1C0100:0x1C0110] = b"\x00" * 16                # patch into blank space
        result, log, flash = self.flash_job(old, bytes(new))
        self.assertEqual(flash, bytes(new))
        acts = {s.lo: s.action for s in result["steps"]}
        self.assertEqual(acts[0x1C0000], "erase")            # same block as the map edit
        self.assertEqual(acts[0x0A0000], "erase")
        self.assertEqual(acts[0x1F0000], "erase")            # the marker block, rewritten
        self.assertEqual(result["steps"][-1].lo, 0x1F0000)   # ...and last
        self.assertEqual(len(result["steps"]), 3)
        self.assertTrue(any("matches the file" in m for m in log))

    def test_marker_1_inside_the_1e0000_block(self):
        # Rewriting that block for marker 1 clears marker 2 as well.
        old = make_image(12)
        new = bytearray(old)
        new[0x40010] ^= 0xFF
        result, log, flash = self.flash_job(old, bytes(new), env={"SIM_MARKER": "0x1E8000",
                                                                  "SIM_MARKER2": "0x60004"})
        self.assertEqual(flash, bytes(new))

    def test_patch_into_blank_needs_no_erase(self):
        old = make_image(13)
        new = bytearray(old)
        new[0x1C0100:0x1C0110] = b"\x00" * 16
        result, log, flash = self.flash_job(old, bytes(new))
        self.assertEqual(flash, bytes(new))
        self.assertEqual([(s.lo, s.action) for s in result["steps"]],
                         [(0x1C0000, "program"), (0x1F0000, "erase")])      # the marker block, last

    # ---- the power goes part-way -------------------------------------------

    M1, M2, VALID = 0x1BFFFC, 0x1EFFFC, b"\x5A" * 4        # as in a real P1 ME9

    def starts(self, flash):
        """Would the ECU start its software? Its boot code looks at these three
        words and nothing else (traced in Ghidra, 0x910F8)."""
        return all(flash[a:a + 4] == self.VALID for a in (0x20000, self.M1, self.M2))

    def cut_everywhere(self, edits):
        """Flash `edits`, cutting the power before every single change to the
        flash in turn. The ECU may only ever start the old or the new software."""
        old = bytearray(b"\xFF" * 0x200000)
        for a in (0x20000, self.M1, self.M2):
            old[a:a + 4] = self.VALID
        for a in (0x30000, 0x1D0000, 0x1E0400):
            old[a:a + 16] = bytes(range(0x11, 0x21))
        new = bytearray(old)
        for a, data in edits:
            new[a:a + len(data)] = data
        old, new = bytes(old), bytes(new)
        env = {"SIM_MARKER": hex(self.M1), "SIM_MARKER2": hex(self.M2), "SIM_ERASE_MS": "1"}
        blocked = 0
        for n in range(1, 200):
            ecu = SimEcu(old, env=dict(env, SIM_POWER_CUT=str(n)))
            path = os.path.join(ecu.tmp, "new.bin")
            with open(path, "wb") as fh:
                fh.write(new)
            try:
                self.run_job(ecu, fast_ops.fast_flash, path)
                done = True
            except PowerCut:
                done = False
            flash = ecu.flash()
            ecu.close()
            if done:
                self.assertEqual(flash, new)
                self.assertTrue(self.starts(flash))
                self.assertGreater(blocked, 3)
                return
            if self.starts(flash):
                self.assertTrue(flash in (old, new), f"cut at change {n}: half a flash would start")
            else:
                blocked += 1
        self.fail("the flash never finished")

    def test_power_cut_maps_and_can_database(self):
        self.cut_everywhere([(0x1D0000, b"\xFF\x01\x02\x03"), (0x1E0400, b"\xFF\x04\x05\x06")])

    def test_power_cut_small_patch_without_erase(self):
        # A hook into code in blank space, which sits in a later block.
        self.cut_everywhere([(0x30004, bytes(4)), (0x1AAA00, b"\x4E\x80\x00\x20" * 2)])

    def test_power_cut_patch_before_the_first_erase(self):
        self.cut_everywhere([(0x30004, bytes(4)), (0x1D0000, b"\xFF\x01\x02\x03")])

    def test_power_cut_first_block(self):
        self.cut_everywhere([(0x20010, bytes(4)), (0x20000 + 0x40, b"\x12\x34\x56\x78")])

    def test_nothing_to_do(self):
        old = make_image(14)
        result, log, flash = self.flash_job(old, old)
        self.assertEqual(result["steps"], [])
        self.assertEqual(flash, old)

    def test_boot_difference_ignored_unless_allowed(self):
        old = make_image(15)
        new = bytearray(old)
        new[0x100:0x104] = b"\0\0\0\0"                       # boot block
        new[0x90100:0x90104] = b"\0\0\0\0"                   # flash driver block
        result, log, flash = self.flash_job(old, bytes(new))
        self.assertEqual(flash, old)                          # untouched
        result, log, flash = self.flash_job(old, bytes(new), allow_boot=True)
        self.assertEqual(flash, bytes(new))

    def test_blank_boot_in_file_is_refused(self):
        old = make_image(16)
        new = bytearray(old)
        new[0:0x20000] = b"\xFF" * 0x20000                    # a stock-loader read: no boot
        with self.assertRaises(ValueError):
            self.flash_job(old, bytes(new), allow_boot=True)

    def test_compare_only_changes_nothing(self):
        old = bytearray(make_image(17))
        old[0x50000] = 0x00
        old = bytes(old)
        new = bytearray(old)
        new[0x50000] = 0xFF                                   # 0 -> 1 needs an erase
        result, log, flash = self.flash_job(old, bytes(new), compare_only=True)
        self.assertEqual(flash, old)
        self.assertEqual([s.lo for s in result["steps"]], [0x50000, 0x1F0000])


if __name__ == "__main__":
    unittest.main()
