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
            # The app-vector block (0xE0000) is always cycled for recoverability
            # and is written LAST.
            self.assertCountEqual(res["written"], [0x40000, 0x08000, subaru.VECTOR_BLOCK])
            self.assertEqual(res["written"][-1], subaru.VECTOR_BLOCK)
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
            # normal block written (+ the app-vector block cycled last); boot
            # block left as it was, and reported.
            self.assertCountEqual(res["written"], [0x40000, subaru.VECTOR_BLOCK])
            self.assertEqual(res["written"][-1], subaru.VECTOR_BLOCK)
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
            self.assertCountEqual(res["written"],
                                  [0x00000, 0x40000, subaru.VECTOR_BLOCK])
            # App-vector block is the very last (re-arms the app); boot is
            # written before it, after the other blocks.
            self.assertEqual(res["written"][-1], subaru.VECTOR_BLOCK)
            self.assertEqual(res["written"][-2], 0x00000)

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
        the kernel, re-diffs by CRC, and finishes. This works by ordinary retry
        because NoDiCE blanks the app-entry vectors FIRST, so a cut leaves the
        ECU in the recoverable 'app missing -> wait for power-up' state (the
        stock loader answers the stage-2 services again) rather than jumping
        into a half-written app. The harder case -- a cut that leaves the
        vectors valid and the ECU hung -- is covered by
        test_hung_ecu_recovered_by_powerup."""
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

    def test_vector_block_cycled_and_written_last_even_if_unchanged(self):
        """A tune change (only a small map block differs) must still cycle the
        app-vector block: blank it first, restore it last. So a cut can never
        leave valid vectors over a half-written app."""
        old = self._make_image()
        new = bytearray(old); new[0x40000] = 0x55; new = bytes(new)
        self.assertEqual(old[subaru.VECTOR_BLOCK:], new[subaru.VECTOR_BLOCK:])  # unchanged
        with SimEcu(image=bytearray(old), require_jump=True) as ecu:
            res = subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                        seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(bytes(ecu.image), new)
            self.assertIn(subaru.VECTOR_BLOCK, res["written"])
            self.assertEqual(res["written"][-1], subaru.VECTOR_BLOCK)

    def test_interrupt_leaves_app_vectors_blank(self):
        """If a flash is interrupted, the app-entry vectors at the top of flash
        must be blank (0xFF) -- that is what keeps the ECU recoverable."""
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
            # The two vector words are blank, so the stock loader would drop
            # into the stage-1 wait, not jump into the half-written app.
            for a in subaru.VECTOR_WORDS:
                self.assertEqual(bytes(ecu.image[a:a + 4]), b"\xFF\xFF\xFF\xFF")

    def test_hung_ecu_recovered_by_powerup(self):
        """An ECU that a bad flash left hung (valid vectors over an erased
        middle) answers nothing over ISO-TP. An ordinary flash attempt fails;
        the 'Wait for power-up' route catches it with the stage-1 frame and
        then flashes it good."""
        old = self._make_image()
        new = bytearray(old); new[0x40000] = 0x42; new = bytes(new)
        # Ordinary attempt against a hung ECU: no answer, so it raises.
        with SimEcu(image=bytearray(old), require_jump=True, hung=True) as ecu:
            with self.assertRaises(proto.SubaruError):
                subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                      seed_to_key_fn=subaru.seed_to_key)
            self.assertTrue(ecu.hung)            # still stuck
        # Recovery route: spams the stage-1 frame, catches it, flashes.
        with SimEcu(image=bytearray(old), require_jump=True, hung=True) as ecu:
            res = subaru.wait_for_powerup_flash(None, new, conn_factory=_can_conn(ecu),
                                                seed_to_key_fn=subaru.seed_to_key)
            self.assertFalse(ecu.hung)           # caught at "power-up"
            self.assertEqual(bytes(ecu.image), new)
            self.assertTrue(res["written"])

    def test_flash_refusal_becomes_plain_message(self):
        """When the running app refuses the programming session (voltage, rpm,
        rolling), NoDiCE surfaces a plain message, not raw hex."""
        old = self._make_image()
        new = bytearray(old); new[0x40000] = 0x01; new = bytes(new)
        with SimEcu(image=bytearray(old), require_jump=True,
                    refuse_session_nrc=0x22) as ecu:
            with self.assertRaises(proto.SubaruError) as cm:
                subaru.flash_firmware(None, new, conn_factory=_can_conn(ecu),
                                      seed_to_key_fn=subaru.seed_to_key)
            msg = str(cm.exception)
            self.assertIn("14", msg)             # names the 14 V refusal
            self.assertRegex(msg.lower(), r"engine|mov|volt")


class Eeprom(unittest.TestCase):
    """The external-EEPROM (clone) path, against the simulated ECU. The CAL
    gate, read, write+read-back-verify, donor backup, and the combined clone."""

    def _img(self, cal=b"AE5L600L", fill=0x00, traced=True):
        img = bytearray(fill.to_bytes(1, "big") * subaru.FLASH_SIZE)
        img[0x2004:0x2004 + 8] = cal
        if traced:                                   # embed the EEPROM driver signature
            sig = subaru.EEPROM_WIRING_SIGNATURES[0][0]
            img[0x6800:0x6800 + len(sig)] = sig
        return bytes(img)

    def test_read_returns_chip_contents(self):
        eep = bytes((i * 5) & 0xFF for i in range(512))
        with SimEcu(image=self._img(), require_jump=True,
                    eeprom=eep, eeprom_size=512) as ecu:
            got = subaru.read_eeprom(None, "AE5L600L", conn_factory=_can_conn(ecu),
                                     seed_to_key_fn=subaru.seed_to_key)
        self.assertEqual(got, eep)

    def test_read_256_byte_chip(self):
        eep = bytes((i * 3) & 0xFF for i in range(256))
        with SimEcu(image=self._img(), require_jump=True,
                    eeprom=eep, eeprom_size=256) as ecu:
            got = subaru.read_eeprom(None, "AE5L600L", conn_factory=_can_conn(ecu),
                                     seed_to_key_fn=subaru.seed_to_key)
        self.assertEqual(got, eep)
        self.assertEqual(len(got), 256)

    def test_untraced_flash_refused_read_and_write(self):
        # No driver signature in the flash -> refused, whatever the CAL says.
        with SimEcu(image=self._img(b"AE5L700L", traced=False), require_jump=True) as ecu:
            with self.assertRaises(subaru.NotBuiltYet):
                subaru.read_eeprom(None, None, conn_factory=_can_conn(ecu),
                                   seed_to_key_fn=subaru.seed_to_key)
            with self.assertRaises(subaru.NotBuiltYet):
                subaru.write_eeprom(None, None, b"\x00" * 512,
                                    conn_factory=_can_conn(ecu),
                                    seed_to_key_fn=subaru.seed_to_key)

    def test_gate_keys_off_signature_not_cal_name(self):
        # A custom tune with an unknown CAL id but the traced driver present is
        # allowed; the same CAL id without the driver is refused.
        tune = bytearray(self._img(b"MYTUNE00", traced=True))
        with SimEcu(image=bytes(tune), require_jump=True,
                    eeprom=b"\x5A" * 512) as ecu:
            got = subaru.read_eeprom(None, None, conn_factory=_can_conn(ecu),
                                     seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(got, b"\x5A" * 512)
        self.assertIsNotNone(subaru.eeprom_wiring(self._img(b"MYTUNE00", traced=True)))
        self.assertIsNone(subaru.eeprom_wiring(self._img(b"AE5L600L", traced=False)))

    def test_real_stock_roms_carry_the_signature(self):
        found = False
        for name in ("AE5L600L-2013-USDM-Subaru-Impreza-WRX-MT.hex",
                     "AE5L500L-2013-USDM-Subaru-Impreza-WRX-MT.hex"):
            path = os.path.join(STOCK_DIR, name)
            if os.path.exists(path):
                found = True
                self.assertIsNotNone(subaru.eeprom_wiring(open(path, "rb").read()),
                                     f"{name} should carry the traced EEPROM signature")
        if not found:
            self.skipTest("stock WRX files not present")

    def test_supported_in_file_offline(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            good = os.path.join(d, "good.bin"); bad = os.path.join(d, "bad.bin")
            open(good, "wb").write(self._img(traced=True))
            open(bad, "wb").write(self._img(traced=False))
            self.assertTrue(subaru.eeprom_supported_in_file(good)[0])
            self.assertFalse(subaru.eeprom_supported_in_file(bad)[0])

    def test_no_chip_stops_cleanly(self):
        with SimEcu(image=self._img(), require_jump=True,
                    eeprom_present=False) as ecu:
            with self.assertRaises(proto.SubaruError):
                subaru.read_eeprom(None, "AE5L600L", conn_factory=_can_conn(ecu),
                                   seed_to_key_fn=subaru.seed_to_key)

    def test_write_verifies_and_reads_back(self):
        new = bytes((0xFF - (i & 0xFF)) for i in range(512))
        with SimEcu(image=self._img(), require_jump=True,
                    eeprom=b"\xFF" * 512, eeprom_size=512) as ecu:
            res = subaru.write_eeprom(None, "AE5L600L", new,
                                      conn_factory=_can_conn(ecu),
                                      seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(res["written"], 512)
            self.assertEqual(bytes(ecu.eeprom), new)

    def test_write_rejects_wrong_size(self):
        with SimEcu(image=self._img(), require_jump=True,
                    eeprom_size=512) as ecu:
            with self.assertRaises(proto.SubaruError):
                subaru.write_eeprom(None, "AE5L600L", b"\x00" * 256,
                                    conn_factory=_can_conn(ecu),
                                    seed_to_key_fn=subaru.seed_to_key)

    def test_write_backs_up_donor_first(self):
        import tempfile
        donor = bytes((i & 0xFF) for i in range(512))
        new = bytes((i * 9) & 0xFF for i in range(512))
        with tempfile.TemporaryDirectory() as d:
            bpath = os.path.join(d, "donor-eeprom.bin")
            with SimEcu(image=self._img(), require_jump=True,
                        eeprom=donor, eeprom_size=512) as ecu:
                subaru.write_eeprom(None, "AE5L600L", new, backup_path=bpath,
                                    conn_factory=_can_conn(ecu),
                                    seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(open(bpath, "rb").read(), donor)  # donor's own data saved

    def test_clone_writes_eeprom_then_flash(self):
        flash = bytearray(self._img())
        flash[0x40000:0x40010] = bytes(range(16))        # a changed block vs donor
        eep = bytes((i * 7) & 0xFF for i in range(512))
        donor_flash = self._img()                         # donor starts different
        with SimEcu(image=bytearray(donor_flash), require_jump=True,
                    eeprom=b"\xFF" * 512, eeprom_size=512) as ecu:
            res = subaru.write_clone(None, "AE5L600L", bytes(flash), eep,
                                     conn_factory=_can_conn(ecu),
                                     seed_to_key_fn=subaru.seed_to_key)
            self.assertEqual(bytes(ecu.eeprom), eep)      # EEPROM cloned
            self.assertIn(0x40000, res["written"])        # flash block written
            self.assertEqual(bytes(ecu.image[0x40000:0x40010]), bytes(range(16)))


class RamLogger(unittest.TestCase):
    """The extended RAM logging channels, read-addresses-patch detection, and
    the version gate (labels only apply when the ECU's code matches)."""

    def _sig_image(self):
        """A flash image carrying the AE5L600L RAM-label version signature."""
        img = bytearray(b"\x00" * subaru.FLASH_SIZE)
        sig, off, _ver, _desc = subaru.RAM_LABEL_SIGNATURES[0]
        img[off:off + len(sig)] = sig
        return bytes(img)

    def test_extended_set_shape(self):
        ext = subaru.extended_parameters()
        names = {p.name for p in ext}
        self.assertIn("knock_retard_instant", names)   # the must-have
        self.assertIn("requested_torque", names)
        for p in ext:
            self.assertTrue(subaru.requires_patch(p))   # all are RAM addresses
            self.assertFalse(p.enabled)                 # added switched off
            if p.data_type == "float":
                self.assertEqual(p.size, 4)
        # no extended channel duplicates a standard SSM channel's quantity
        self.assertFalse(names & {p.name for p in subaru.standard_parameters()})

    def test_float_channel_decodes(self):
        p = next(p for p in subaru.extended_parameters() if p.name == "knock_retard_instant")
        import struct
        raw = int.from_bytes(struct.pack(">f", -1.5), "big")
        self.assertAlmostEqual(p.native_value(raw), -1.5, places=4)

    def test_patch_detected_when_present(self):
        with SimEcu(read_addresses_patch=True) as ecu:
            self.assertTrue(subaru.read_addresses_patch_present(proto.SsmClient(ecu.tester_channel())))

    def test_patch_absent_on_stock(self):
        with SimEcu(read_addresses_patch=False) as ecu:
            self.assertFalse(subaru.read_addresses_patch_present(proto.SsmClient(ecu.tester_channel())))

    def test_enable_supported_extended_on_patched_matching_rom(self):
        params = subaru.standard_parameters()[:2] + subaru.extended_parameters()
        with SimEcu(image=self._sig_image(), read_addresses_patch=True) as ecu:
            off = subaru.enable_supported_extended(params, proto.SsmClient(ecu.tester_channel()))
        self.assertEqual(off, [])
        self.assertTrue(all(p.enabled for p in params if subaru.requires_patch(p)))

    def test_version_signature_real_files(self):
        sig = subaru.RAM_LABEL_SIGNATURES[0][0]
        p600 = os.path.join(STOCK_DIR, "AE5L600L-2013-USDM-Subaru-Impreza-WRX-MT.hex")
        p500 = os.path.join(STOCK_DIR, "AE5L500L-2013-USDM-Subaru-Impreza-WRX-MT.hex")
        if not os.path.exists(p600) or not os.path.exists(p500):
            self.skipTest("stock WRX files not present")
        b600, b500 = open(p600, "rb").read(), open(p500, "rb").read()
        self.assertEqual(b600.count(sig), 1)            # present once in AE5L600L
        self.assertEqual(b500.count(sig), 0)            # absent in AE5L500L
        off = subaru.RAM_LABEL_SIGNATURES[0][1]
        self.assertEqual(b600[off:off + len(sig)], sig)  # at the expected offset

    def test_version_signature_detected(self):
        with SimEcu(image=self._sig_image(), read_addresses_patch=True) as ecu:
            self.assertEqual(subaru.ram_labels_version(proto.SsmClient(ecu.tester_channel())),
                             "AE5L600L")

    def test_wrong_version_turns_labels_off(self):
        # Patch present but the ECU's code doesn't carry the AE5L600L signature
        # (all-zero flash): labels must be turned off, not shown as real values.
        params = subaru.extended_parameters()
        for p in params:
            p.enabled = True
        msgs = []
        with SimEcu(read_addresses_patch=True) as ecu:   # default image = zeros, no signature
            off = subaru.enable_supported_extended(params, proto.SsmClient(ecu.tester_channel()),
                                                   on_status=msgs.append)
        self.assertTrue(off)
        self.assertTrue(all(not p.enabled for p in params))
        self.assertTrue(any("doesn't match" in m or "wrong version" in m for m in msgs))

    def test_extended_disabled_on_stock_rom(self):
        params = subaru.extended_parameters()
        for p in params:
            p.enabled = True                            # as if auto-enabled
        msgs = []
        with SimEcu(read_addresses_patch=False) as ecu:
            off = subaru.enable_supported_extended(params, proto.SsmClient(ecu.tester_channel()),
                                                    on_status=msgs.append)
        self.assertTrue(off)                            # reported which were turned off
        self.assertTrue(all(not p.enabled for p in params))
        self.assertTrue(any("read-addresses patch" in m for m in msgs))

    def test_logger_reads_instant_knock_retard(self):
        params = [p for p in subaru.extended_parameters() if p.name == "knock_retard_instant"]
        params[0].enabled = True
        with SimEcu(image=self._sig_image(), read_addresses_patch=True) as ecu:
            sess = operations.SubaruLoggerSession(None, params, conn_factory=lambda: _Conn(ecu))
            with sess._open() as can:          # noqa: SLF001 - drive the poll directly
                sess._register(can)
                vals = sess._poll(can)
        self.assertAlmostEqual(params[0].native_value(vals[0]), -1.5, places=3)


@unittest.skipUnless(KERNEL_SIM, "no C compiler for the kernel sim")
class RealKernelEeprom(unittest.TestCase):
    """Drive the REAL kernel's EEPROM handlers (kernel.c) on the simulated HAL."""

    def test_info_read_write(self):
        eep = bytes((i * 11) & 0xFF for i in range(512))
        ecu = KernelSim(eeprom=eep, eeprom_size=512)
        self.addCleanup(ecu.close)
        k = KernelClient(ecu)
        self.assertEqual(k.eeprom_info(), 512)
        self.assertEqual(k.eeprom_read(0, 512), eep)
        new = bytes((i & 1) * 0x5A for i in range(512))
        self.assertEqual(k.eeprom_write(0, new), 0)
        self.assertEqual(k.eeprom_read(0, 512), new)

    def test_info_256(self):
        ecu = KernelSim(eeprom_size=256)
        self.addCleanup(ecu.close)
        self.assertEqual(KernelClient(ecu).eeprom_info(), 256)

    def test_no_chip_refused(self):
        ecu = KernelSim(eeprom_none=True)
        self.addCleanup(ecu.close)
        self.assertIsNone(KernelClient(ecu).eeprom_info())


class StockFile(unittest.TestCase):
    def test_stock_file_note(self):
        self.assertIn("available", subaru.stock_file_note("AE5L600L"))
        self.assertIn("available", subaru.stock_file_note("AE5L500L"))
        self.assertIn("No stock file for AE5L700L", subaru.stock_file_note("AE5L700L"))
        self.assertIn("matches", subaru.stock_file_note("ZZUNKNOWN"))
        self.assertIsNone(subaru.stock_file_note(""))

    def test_identity_shows_stock_line(self):
        with SimEcu(cal_id="AE5L700L") as ecu:
            res = subaru.read_identity(None, conn_factory=lambda: _Conn(ecu))
        self.assertTrue(any("No stock file for AE5L700L" in ln for ln in res["lines"]))


class ChecksumsOnFlash(unittest.TestCase):
    """The checksum table is corrected before a Subaru flash, and the UI adapter
    reports/corrects with the Subaru rules (not the Volvo ones)."""

    def test_no_table_image_passes_through(self):
        img = bytearray(b"\x00" * subaru.FLASH_SIZE)      # no checksum table
        msgs = []
        out = subaru._correct_checksums(bytes(img), msgs.append)
        self.assertEqual(out, bytes(img))
        self.assertTrue(any("No Subaru checksum table" in m for m in msgs))

    @unittest.skipUnless(os.path.exists(STOCK_600), "stock WRX file not present")
    def test_tampered_file_is_corrected_before_flash(self):
        data = bytearray(open(STOCK_600, "rb").read())
        data[0x50000] ^= 0xFF                              # break a checked range
        self.assertIsNotNone(cs.problem(bytes(data)))
        out = subaru._correct_checksums(bytes(data), lambda m: None)
        self.assertIsNone(cs.problem(out))                 # corrected
        self.assertEqual(out[0x50000], data[0x50000])      # the data byte itself is untouched

    @unittest.skipUnless(os.path.exists(STOCK_600), "stock WRX file not present")
    def test_ui_adapter_matches_subaru_rules(self):
        from nodice import operations
        rules = operations.checksum_rules("Subaru")
        good = open(STOCK_600, "rb").read()
        self.assertTrue(rules.check(good)["ok"])
        bad = bytearray(good); bad[0x50000] ^= 0xFF
        res = rules.check(bytes(bad))
        self.assertFalse(res["ok"])
        self.assertIsNone(res["problem"])                  # checkable, just wrong
        fixed, changed = rules.correct_for_flash(bytes(bad), [(0, subaru.FLASH_SIZE)])
        self.assertTrue(changed)
        self.assertTrue(rules.check(fixed)["ok"])

    def test_flash_plan_reports_subaru_checksum(self):
        import tempfile
        from nodice import operations
        with tempfile.TemporaryDirectory() as d:
            if not os.path.exists(STOCK_600):
                self.skipTest("stock WRX file not present")
            path = os.path.join(d, "tune.bin")
            open(path, "wb").write(open(STOCK_600, "rb").read())
            plan = operations.flash_plan(0x7E0, path, platform="Subaru")
            self.assertIsNotNone(plan["checksum"])
            self.assertTrue(plan["checksum"]["ok"])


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
