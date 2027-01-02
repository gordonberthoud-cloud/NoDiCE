"""Subaru (Denso SH7058, CAN) support: SSM identify + logging, the stock
seed/key, checksums, the kernel read protocol, and the read/flash gate.

Everything runs against the simulated ECU in tests/subaru_host.py or on pure
data -- no hardware, no car. The platform is flagged NEVER TESTED; this proves
the bytes are shaped right.
"""

import os
import unittest

from nodice import operations, checksums_subaru as cs
from nodice.platforms import subaru, registry
from nodice.protocols import subaru as proto
from nodice.protocols.subaru import SsmClient, KernelClient

from tests.subaru_host import SimEcu
from tests.subaru_kernel_sim import build_sim as build_kernel_sim, KernelSim

KERNEL_SIM = build_kernel_sim()          # None without a C compiler (tests then skip)

STOCK_DIR = "/mnt/project-files/bins/Subaru WRX 2013"
STOCK_600 = os.path.join(STOCK_DIR, "AE5L600L-2013-USDM-Subaru-Impreza-WRX-MT.hex")


class SeedKey(unittest.TestCase):
    def test_deterministic_and_four_bytes(self):
        key = subaru.seed_to_key(b"\x11\x22\x33\x44")
        self.assertEqual(len(key), 4)
        self.assertEqual(key, subaru.seed_to_key(b"\x11\x22\x33\x44"))

    def test_different_seeds_differ(self):
        self.assertNotEqual(subaru.seed_to_key(b"\x00\x00\x00\x01"),
                            subaru.seed_to_key(b"\x00\x00\x00\x02"))

    def test_rejects_wrong_length(self):
        with self.assertRaises(ValueError):
            subaru.seed_to_key(b"\x01\x02\x03")


class Identify(unittest.TestCase):
    def test_reads_ids(self):
        with SimEcu(cal_id="AE5L600L", vin="JF1GR7E6XDG123456") as ecu:
            res = subaru.read_identity(None, conn_factory=lambda: _Conn(ecu))
        self.assertEqual(res["cal_id"], "AE5L600L")
        self.assertEqual(res["ecu_id"], "8A12587007")
        self.assertEqual(res["vin"], "JF1GR7E6XDG123456")
        self.assertTrue(res["untested"])
        self.assertTrue(any("2013 USDM WRX" in line for line in res["lines"]))

    def test_describe_cal_id(self):
        self.assertIn("2013 USDM WRX", subaru.describe_cal_id("AE5L700L")["car"])
        self.assertIn("update", subaru.describe_cal_id("AE5L700L")["note"])
        self.assertIn("STI", subaru.describe_cal_id("AE5Z500V")["note"])


class Logging(unittest.TestCase):
    def test_items_and_split(self):
        params = subaru.standard_parameters()
        rpm = [p for p in params if p.name == "rpm"][0]
        # rpm is id 0x0E, 2 bytes -> items 0x0E, 0x0F.
        items = subaru.log_items([rpm])
        self.assertEqual(items, [0x0E, 0x0F])
        raw = subaru.split_reply([rpm], bytes([0x1A, 0xF8]))
        self.assertEqual(raw, [0x1AF8])
        self.assertEqual(rpm.format_value(0x1AF8), 0x1AF8 * 0.25)

    def test_disabled_params_skipped(self):
        params = subaru.standard_parameters()[:1] + subaru.extended_parameters()
        # extended ones are disabled by default.
        self.assertEqual(subaru.log_items(params), subaru.log_items(params[:1]))

    def test_session_polls_sim(self):
        params = [p for p in subaru.standard_parameters() if p.name in ("rpm", "coolant", "battery")]
        with SimEcu() as ecu:
            s = operations.SubaruLoggerSession(None, params, conn_factory=lambda: _Conn(ecu))
            with s._open() as conn:
                s._register(conn.can)
                raw = s._poll(conn.can)
        # rpm=2 items, coolant=1, battery=1 -> 3 parameters back.
        self.assertEqual(len(raw), 3)
        # coolant id 0x08 -> byte 0x08 -> value 0x08-40.
        coolant = [p for p in params if p.name == "coolant"][0]
        i = params.index(coolant)
        self.assertEqual(coolant.format_value(raw[i]), 0x08 - 40)

    def test_factory_picks_subaru_session(self):
        self.assertIsInstance(
            operations.logger_session(None, [], None, platform="Subaru"),
            operations.SubaruLoggerSession)
        self.assertTrue(registry.has_cap("Subaru", "logger"))


class KernelRead(unittest.TestCase):
    def test_kernel_id_read_and_crc(self):
        import zlib
        img = bytearray(subaru.FLASH_SIZE)
        img[0x1000:0x1010] = bytes(range(16))
        with SimEcu(image=img) as ecu:
            k = KernelClient(ecu.tester_channel())
            self.assertEqual(k.kernel_id(), "NODICE-SIM")
            self.assertEqual(k.read_area(0x1000, 16), bytes(range(16)))
            self.assertEqual(k.crc32(0x1000, 16), zlib.crc32(bytes(range(16))) & 0xFFFFFFFF)

    def test_payload_checksum_rule(self):
        # 0x5AA5A55A - sum of BE words, like the real uploader.
        payload = b"\x00\x00\x00\x01\x00\x00\x00\x02"
        self.assertEqual(proto.kernel_payload_checksum(payload), (0x5AA5A55A - 3) & 0xFFFFFFFF)


@unittest.skipIf(KERNEL_SIM is None, "the pretend SH7058 needs Linux/macOS and a C compiler")
class RealKernel(unittest.TestCase):
    """Drive the REAL kernel code (firmware/subaru_kernel/src/kernel.c) on a
    simulated SH7058: the read path over full ISO-TP, end to end."""

    def _ecu(self, flash=None):
        ecu = KernelSim(flash)
        self.addCleanup(ecu.close)
        return ecu

    def test_id(self):
        k = KernelClient(self._ecu())
        self.assertEqual(k.kernel_id(), "NODICE-SUB1")

    def test_read_area_single_and_multiframe(self):
        img = bytearray(b"\xFF" * 0x100000)
        img[0x20000:0x20000 + 300] = bytes((i * 7) & 0xFF for i in range(300))
        k = KernelClient(self._ecu(bytes(img)))
        self.assertEqual(k.read_area(0x20000, 4), bytes(img[0x20000:0x20004]))     # single frame
        self.assertEqual(k.read_area(0x20000, 300), bytes(img[0x20000:0x20000 + 300]))  # multi-frame

    def test_crc_matches_zlib(self):
        import zlib
        img = bytearray(b"\xFF" * 0x100000)
        img[0:0x1000] = bytes(range(256)) * 16
        k = KernelClient(self._ecu(bytes(img)))
        self.assertEqual(k.crc32(0, 0x1000), zlib.crc32(bytes(img[0:0x1000])) & 0xFFFFFFFF)

    def test_read_refuses_unmapped(self):
        k = KernelClient(self._ecu())
        with self.assertRaises(Exception):
            k.read_area(0x400000, 16)          # above the 1 MB flash, not RAM

    def test_write_path_enable_erase_write_verify(self):
        import zlib
        img = bytearray(b"\x00" * 0x100000)    # a 4 KB block starts all-0x00
        k = KernelClient(self._ecu(bytes(img)))
        # Writing before erase must be refused (can't set 0->1 bits).
        k.flash_enable()
        with self.assertRaises(Exception):
            k.write_block(0x00000, b"\xAA" * 128)
        # Erase, then write, then read back.
        self.assertEqual(k.erase_block(0x00000), 0)
        self.assertEqual(k.read_area(0x00000, 4), b"\xFF\xFF\xFF\xFF")  # erased
        payload = bytes((i * 3) & 0xFF for i in range(0x1000))
        for off in range(0, 0x1000, 0x80):
            k.write_block(off, payload[off:off + 0x80])
        got = b"".join(k.read_area(o, 0x400) for o in range(0, 0x1000, 0x400))
        self.assertEqual(got, payload)
        self.assertEqual(k.crc32(0x00000, 0x1000),
                         zlib.crc32(payload) & 0xFFFFFFFF)
        k.flash_disable()


class Checksums(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(STOCK_600), "stock WRX file not present")
    def test_stock_file_verifies(self):
        data = open(STOCK_600, "rb").read()
        ok, es = cs.check(data)
        self.assertTrue(ok)
        self.assertGreaterEqual(len(es), 11)
        self.assertIsNone(cs.problem(data))

    def test_correct_fixes_a_tampered_byte(self):
        if not os.path.exists(STOCK_600):
            self.skipTest("stock WRX file not present")
        data = bytearray(open(STOCK_600, "rb").read())
        data[0x50000] ^= 0xFF                     # inside the main checked range
        self.assertIsNotNone(cs.problem(bytes(data)))
        fixed = cs.correct(bytes(data))
        self.assertIsNone(cs.problem(fixed))

    def test_rejects_wrong_size(self):
        with self.assertRaises(ValueError):
            cs.check(b"\x00" * 1000)


class Gating(unittest.TestCase):
    def test_registry(self):
        self.assertIn("Subaru", registry.PLATFORMS)
        self.assertEqual(registry.protocol("Subaru"), "subaru")
        self.assertEqual(registry.group_of("Subaru"), "Subaru")
        for cap in ("logger", "read", "flash", "obd"):
            self.assertTrue(registry.has_cap("Subaru", cap))
        for cap in ("pin", "d2dtc", "carconfig", "tcu", "checksum"):
            self.assertFalse(registry.has_cap("Subaru", cap))
        self.assertNotIn("Subaru", registry.TESTED)
        self.assertFalse(registry.supported("Subaru"))

    def test_kernel_image_bundled(self):
        img = subaru.kernel_image()
        self.assertGreater(len(img), 0)
        # Fits the boot loader's 128-byte TransferData blocks and the payload.
        enc, dlen = proto.build_kernel_payload(img, proto.KERNEL_START_ADDR)
        self.assertEqual(dlen % proto.UPLOAD_BLOCK, 0)
        self.assertEqual(len(enc), dlen)


def _can_conn(ecu):
    """A conn_factory for read/flash: yields the sim's raw CAN channel."""
    class _CM:
        def __enter__(self_):
            return ecu.tester_channel()
        def __exit__(self_, *exc):
            return False
    return lambda: _CM()


class ReadFlashEndToEnd(unittest.TestCase):
    """Drive the whole read + write path (unlock, upload the kernel, read,
    erase/write, verify) against the simulated ECU."""

    def _make_image(self, fill=0x00):
        img = bytearray(fill.to_bytes(1, "big") * subaru.FLASH_SIZE)
        img[0x2004:0x2004 + 8] = b"AE5L600L"
        return bytes(img)

    def test_full_upload_then_read(self):
        base = self._make_image()
        for i in range(0x40000, 0x40100):
            base = base[:i] + bytes([i & 0xFF]) + base[i + 1:]
        with SimEcu(image=base, require_jump=True) as ecu:
            got = subaru.read_firmware(None, conn_factory=_can_conn(ecu),
                                       seed_to_key_fn=subaru.seed_to_key)
        self.assertEqual(got, base)
        self.assertTrue(ecu.unlocked)            # the upload really unlocked it
        self.assertTrue(ecu.kernel_running)      # and jumped into the kernel
        self.assertEqual(proto.decrypt_payload(
            bytes(ecu.kernel_ram[a] for a in sorted(ecu.kernel_ram)))[:-4],
            subaru.kernel_image().ljust(
                len(ecu.kernel_ram) - 4, b"\x00")[:len(ecu.kernel_ram) - 4])

    def test_flash_only_changed_blocks(self):
        old = self._make_image()
        new = bytearray(old)
        new[0x40000:0x40010] = b"\xAA" * 16     # one 128 KB block differs
        new[0x08000:0x08010] = b"\xBB" * 16     # and a non-boot 4 KB block
        new = bytes(new)
        with SimEcu(image=bytearray(old), require_jump=True) as ecu:
            res = subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                        seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(bytes(ecu.image), new)
            self.assertCountEqual(res["written"], [0x40000, 0x08000])
            self.assertFalse(ecu.flash_enabled)  # re-protected at the end

    def test_boot_area_skipped_by_default(self):
        old = self._make_image()
        new = bytearray(old)
        new[0x00010:0x00020] = b"\xBB" * 16     # boot block 0x0000 differs
        new[0x40000:0x40010] = b"\xAA" * 16     # and a normal block
        new = bytes(new)
        with SimEcu(image=bytearray(old), require_jump=True) as ecu:
            res = subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                        seed_to_key_fn=subaru.seed_to_key)
            # normal block written; boot block left as it was, and reported
            self.assertEqual(res["written"], [0x40000])
            self.assertEqual(res["skipped_boot"], [0x00000])
            self.assertEqual(bytes(ecu.image[0x00000:0x01000]), old[0x00000:0x01000])
            self.assertEqual(bytes(ecu.image[0x40000:0x41000]), new[0x40000:0x41000])

    def test_boot_area_written_when_opted_in(self):
        old = self._make_image()
        new = bytearray(old)
        new[0x00010:0x00020] = b"\xBB" * 16
        new[0x40000:0x40010] = b"\xAA" * 16
        new = bytes(new)
        with SimEcu(image=bytearray(old), require_jump=True) as ecu:
            res = subaru.flash_firmware(None, new, write_boot=True,
                                        conn_factory=_can_conn(ecu),
                                        seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(bytes(ecu.image), new)           # fully matches now
            self.assertCountEqual(res["written"], [0x00000, 0x40000])
            self.assertEqual(res["written"][-1], 0x00000)     # boot block LAST

    def test_only_boot_differs_is_a_noop_by_default(self):
        old = self._make_image()
        new = bytearray(old); new[0x00010] = 0x77; new = bytes(new)
        with SimEcu(image=bytearray(old), require_jump=True) as ecu:
            res = subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                        seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(res["written"], [])
            self.assertEqual(res["skipped_boot"], [0x00000])
            self.assertEqual(bytes(ecu.image), old)           # nothing written

    def test_flash_noop_when_identical(self):
        img = self._make_image()
        with SimEcu(image=bytearray(img), require_jump=True) as ecu:
            res = subaru.flash_firmware(None, img, conn_factory=_can_conn(ecu),
                                        seed_to_key_fn=subaru.seed_to_key)
        self.assertEqual(res["written"], [])

    def test_backup_before_flash(self):
        old = self._make_image()
        new = bytearray(old); new[0x40000] = 0x99; new = bytes(new)
        bpath = os.path.join(os.path.dirname(__file__), "_subaru_backup.bin")
        try:
            with SimEcu(image=bytearray(old), require_jump=True) as ecu:
                subaru.flash_firmware(None, new, backup_path=bpath,
                                      conn_factory=_can_conn(ecu),
                                      seed_to_key_fn=subaru.seed_to_key)
            with open(bpath, "rb") as fh:
                self.assertEqual(fh.read(), old)    # backup is the ORIGINAL
        finally:
            if os.path.exists(bpath):
                os.remove(bpath)

    def test_resume_after_interruption(self):
        old = self._make_image()
        new = bytearray(old)
        new[0x20000] = 0x11; new[0x40000] = 0x22; new[0x60000] = 0x33
        new = bytes(new)
        stop_flag = {"n": 0}
        def stop():
            stop_flag["n"] += 1
            return stop_flag["n"] > 2           # stop partway through
        with SimEcu(image=bytearray(old), require_jump=True) as ecu:
            with self.assertRaises(proto.SubaruError):
                subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                      should_stop=stop,
                                      seed_to_key_fn=subaru.seed_to_key)
            self.assertNotEqual(bytes(ecu.image), new)   # not finished
            # Re-run: kernel still up (a dropped cable), resumes from the rest.
            res = subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                        seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(bytes(ecu.image), new)
            self.assertTrue(res["written"])

    def test_recovers_after_power_loss(self):
        """Power lost mid-write wipes the kernel from RAM (unlike a dropped
        cable). Recovery: on the next attempt NoDiCE re-unlocks and re-uploads
        the kernel, re-diffs by CRC, and finishes -- the flash itself erases
        only what is still different. The flashed flash survives a power cut
        (it is non-volatile), so the partly-written ECU is recoverable as long
        as the boot area is intact (it is, being protected by default)."""
        old = self._make_image()
        new = bytearray(old)
        new[0x20000] = 0x11; new[0x40000] = 0x22; new[0x60000] = 0x33
        new = bytes(new)
        stop_flag = {"n": 0}
        def stop():
            stop_flag["n"] += 1
            return stop_flag["n"] > 2
        with SimEcu(image=bytearray(old), require_jump=True) as ecu:
            with self.assertRaises(proto.SubaruError):
                subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                      should_stop=stop,
                                      seed_to_key_fn=subaru.seed_to_key)
            # Simulate the ECU losing power: the RAM kernel is gone, the ECU is
            # back in its stock boot loader (locked, nothing uploaded). The
            # flash contents written so far survive.
            flash_after_cut = bytes(ecu.image)
            ecu.kernel_running = False
            ecu.unlocked = False
            ecu.prog_session = False
            ecu.kernel_ram = {}
            ecu.uploaded_payload = None
            # Re-run the same flash. It must notice there is no kernel, upload a
            # fresh one (unlock again), and finish from the flash's real state.
            res = subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                        seed_to_key_fn=subaru.seed_to_key)
            self.assertTrue(ecu.kernel_running)   # a fresh kernel was uploaded
            self.assertTrue(ecu.unlocked)         # after re-unlocking
            self.assertEqual(bytes(ecu.image), new)
            self.assertTrue(res["written"])
            self.assertNotEqual(flash_after_cut, new)  # the cut really was partway


class _Conn:
    """Wraps a SimEcu as the context manager identify/logging expect, handing
    back an SsmClient on the sim's tester channel."""

    def __init__(self, ecu):
        self._ecu = ecu

    def __enter__(self):
        return SsmClient(self._ecu.tester_channel())

    def __exit__(self, *exc):
        return False


if __name__ == "__main__":
    unittest.main()
