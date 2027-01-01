"""P3/UDS with a PIN: security unlock on read + logging, and the ungated P3
flash (loader required). No car; the UDS client / ECU is faked.
"""
import os
import struct
import tempfile
import unittest

from nodice import operations
from nodice.protocols import security as _sec


def _loader_vbf(call=0x00400000, data=b"\xA1\xB2\xC3\xD4"):
    """A minimal secondary-bootloader VBF with one block and a call address."""
    header = (b"vbf_version = 2.5;\nheader {\n  sw_part_type = SBL;\n  call = 0x%08X;\n}\n" % call)
    body = struct.pack(">I", call) + struct.pack(">I", len(data)) + data + b"\x00\x00"
    return header + body


class SecurityUnlockHelper(unittest.TestCase):
    def test_unlock_called_with_pin_derived_key(self):
        seen = {}

        class Client:
            def unlock(self, key_fn):
                seen["key"] = key_fn(b"\x01\x02\x03")   # a 3-byte seed

        operations._uds_security_unlock(Client(), "P3", {"pin": "0x1234567890"},
                                        lambda m: None)
        # the key is exactly the Volvo UDS key for that PIN+seed
        expected = _sec.volvo_uds_key(_sec.pin_to_bytes("0x1234567890"), b"\x01\x02\x03")
        self.assertEqual(seen["key"], expected)

    def test_no_pin_does_not_unlock(self):
        class Client:
            def unlock(self, key_fn):
                raise AssertionError("must not unlock without a PIN")

        said = []
        operations._uds_security_unlock(Client(), "P3", {}, said.append)
        self.assertTrue(any("PIN" in m for m in said))


class _Ecu:
    """A tiny UDS ECU: records routines asked and bytes written; gates 0x23
    reads behind security access until unlock() has happened."""

    def __init__(self, require_unlock=True):
        self.require_unlock = require_unlock
        self.unlocked = False
        self.routines = []
        self.written = bytearray()
        self.loaded = bytearray()
        self._in_sbl = False

    # session / security
    def session(self, t):
        pass

    def unlock(self, key_fn):
        key_fn(b"\x00\x01\x02")
        self.unlocked = True

    # memory read (0x23)
    def read_memory_by_address(self, addr, size, addr_bytes=4, size_bytes=2):
        if self.require_unlock and not self.unlocked:
            from nodice.protocols.uds import UdsError
            raise UdsError(0x23, 0x33)          # security access denied
        return bytes((addr + i) & 0xFF for i in range(size))

    # flash primitives
    def download(self, addr, data, on_progress=None):
        (self.loaded if self._in_sbl else self.written).extend(data)
        return len(data)

    def start_bootloader(self, call):
        self.routines.append(("start", call)); self._in_sbl = False

    def erase(self, addr, size):
        self.routines.append(("erase", addr, size))

    def check_valid_application(self):
        self.routines.append(("valid",))


class ReadUnlock(unittest.TestCase):
    """The read path unlocks before 0x23 when a PIN is supplied (via a patched
    ClientConnection, so no adapter is needed)."""

    def _run(self, security):
        from unittest import mock
        ecu = _Ecu()

        class Conn:
            client = ecu
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(operations, "ClientConnection", lambda *a, **k: Conn()), \
             mock.patch.object(operations, "_new_recorder", lambda *a, **k: None), \
             mock.patch.object(operations, "noting", lambda rec, fn: fn):
            out = os.path.join(tmp, "read.bin")
            n = operations._client_read_regions(
                object(), "P3", 0x10, [(0x20000, 0x20010)], out, None,
                None, lambda m: None, lambda n: None, lambda: False, security=security)
        return ecu, n

    def test_read_with_pin_unlocks_then_reads(self):
        ecu, n = self._run({"pin": "0x1234567890"})
        self.assertTrue(ecu.unlocked)
        self.assertEqual(n, 0x10)

    def test_read_without_pin_reports_needs_pin(self):
        with self.assertRaisesRegex(RuntimeError, "PIN"):
            self._run({})          # locked ECU + no PIN -> honest "needs the PIN"


class BundledP3Loaders(unittest.TestCase):
    """P3 carries NoDiCE's own loaders (Denso and ME9), so a P3 flash needs no
    external .vbf -- the old tool's behaviour (it bundled the same blobs, and
    let the user pick the engine)."""

    def _ok(self, path):
        from nodice.formats import load_firmware
        self.assertIsNotNone(path)
        self.assertTrue(os.path.exists(path))
        sbl = load_firmware(path)
        self.assertEqual(sbl.source, "vbf")
        self.assertTrue(sbl.call)          # has an entry point to start
        self.assertTrue(sbl.chunks)        # and data to load
        return sbl

    def test_denso_is_the_default(self):
        self._ok(operations.default_uds_loader("P3", 0x10))
        self.assertEqual(operations.default_uds_loader("P3", 0x10),
                         operations.default_uds_loader("P3", 0x10, "denso"))

    def test_me9_variant_picks_a_different_loader(self):
        denso = operations.default_uds_loader("P3", 0x10, "denso")
        me9 = operations.default_uds_loader("P3", 0x10, "me9")
        self._ok(me9)
        self.assertNotEqual(denso, me9)    # two distinct bundled files
        self.assertTrue(me9.endswith("p3_me9_sbl.vbf"))

    def test_other_uds_platforms_bundle_no_loader(self):
        for plat in ("SPA", "P1_UDS", "P2_UDS"):
            self.assertIsNone(operations.default_uds_loader(plat, 0x10), plat)
            self.assertIsNone(operations.default_uds_loader(plat, 0x10, "me9"), plat)


class P3FlashUngated(unittest.TestCase):
    def test_other_uds_platform_refuses_before_any_car_traffic(self):
        # A UDS platform whose flash path can't complete (SPA) refuses before
        # touching the car -- only P3 is ungated and ships a loader.
        class Boom:
            def __getattr__(self, _):
                raise AssertionError("touched the device before refusing")
        with tempfile.TemporaryDirectory() as tmp:
            fw = os.path.join(tmp, "fw.bin")
            with open(fw, "wb") as fh:
                fh.write(b"\x11" * 0x40)
            with self.assertRaisesRegex(ValueError, "secondary bootloader|isn't finished|won't"):
                operations.flash_firmware(Boom(), 0x10, fw, platform="SPA",
                                          security={"pin": "0x1"})

    def test_p3_refuses_if_the_bundled_loader_is_missing(self):
        # The no-loader safety net: if the bundled Denso loader is gone and no
        # loader file is given, P3 refuses before any car traffic.
        from unittest import mock
        class Boom:
            def __getattr__(self, _):
                raise AssertionError("touched the device before refusing")
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(operations, "default_uds_loader", lambda *a, **k: None):
            fw = os.path.join(tmp, "fw.bin")
            with open(fw, "wb") as fh:
                fh.write(b"\x11" * 0x40)
            with self.assertRaisesRegex(ValueError, "[Nn]o loader"):
                operations.flash_firmware(Boom(), 0x10, fw, platform="P3",
                                          security={"pin": "0x1"})

    def test_p3_with_no_file_uses_the_bundled_loader(self):
        from unittest import mock
        from nodice.formats import load_firmware
        ecu = _Ecu(require_unlock=False)

        class Conn:
            client = ecu
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(operations, "ClientConnection", lambda *a, **k: Conn()), \
             mock.patch.object(operations, "_new_recorder", lambda *a, **k: None), \
             mock.patch.object(operations, "noting", lambda rec, fn: fn):
            fw = os.path.join(tmp, "fw.bin")
            firmware = b"\x55" * 0x30
            with open(fw, "wb") as fh:
                fh.write(firmware)
            ecu._in_sbl = True      # loader bytes go to .loaded until start flips it
            res = operations.flash_firmware(           # NO sbl_path given
                object(), 0x10, fw, base_address=0x20000, platform="P3",
                security={"pin": "0x1234567890"},
                on_status=lambda m: None, on_state=lambda s: None,
                on_progress=lambda n: None)
        bundled = load_firmware(operations.default_uds_loader("P3", 0x10))
        start = next(r for r in ecu.routines if r[0] == "start")
        self.assertEqual(start[1], bundled.call)            # started the bundled loader
        self.assertEqual(len(ecu.loaded), bundled.total_bytes)  # its bytes were loaded
        self.assertEqual(bytes(ecu.written), firmware)      # then the firmware
        self.assertTrue(res["written"])

    def test_p3_me9_variant_uses_the_me9_bundled_loader(self):
        from unittest import mock
        from nodice.formats import load_firmware
        ecu = _Ecu(require_unlock=False)

        class Conn:
            client = ecu
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(operations, "ClientConnection", lambda *a, **k: Conn()), \
             mock.patch.object(operations, "_new_recorder", lambda *a, **k: None), \
             mock.patch.object(operations, "noting", lambda rec, fn: fn):
            fw = os.path.join(tmp, "fw.bin")
            with open(fw, "wb") as fh:
                fh.write(b"\x55" * 0x30)
            ecu._in_sbl = True
            operations.flash_firmware(           # NO sbl_path; engine = ME9
                object(), 0x10, fw, base_address=0x20000, platform="P3",
                loader_variant="me9", security={"pin": "0x1234567890"},
                on_status=lambda m: None, on_state=lambda s: None,
                on_progress=lambda n: None)
        me9 = load_firmware(operations.default_uds_loader("P3", 0x10, "me9"))
        start = next(r for r in ecu.routines if r[0] == "start")
        self.assertEqual(start[1], me9.call)                 # started the ME9 loader
        self.assertEqual(len(ecu.loaded), me9.total_bytes)   # the ME9 loader's bytes

    def test_flash_with_loader_runs_full_sequence(self):
        from unittest import mock
        ecu = _Ecu(require_unlock=False)

        class Conn:
            client = ecu
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(operations, "ClientConnection", lambda *a, **k: Conn()), \
             mock.patch.object(operations, "_new_recorder", lambda *a, **k: None), \
             mock.patch.object(operations, "noting", lambda rec, fn: fn):
            fw = os.path.join(tmp, "fw.bin")
            firmware = b"\x55" * 0x30
            with open(fw, "wb") as fh:
                fh.write(firmware)
            loader = os.path.join(tmp, "loader.vbf")
            with open(loader, "wb") as fh:
                fh.write(_loader_vbf(call=0x00400000))
            ecu._in_sbl = True      # loader bytes go to .loaded until start_bootloader flips it
            res = operations.flash_firmware(
                object(), 0x10, fw, base_address=0x20000, platform="P3",
                sbl_path=loader, security={"pin": "0x1234567890"},
                on_status=lambda m: None, on_state=lambda s: None,
                on_progress=lambda n: None)
        kinds = [r[0] for r in ecu.routines]
        self.assertIn("start", kinds)                 # started the loader (0x0301)
        self.assertIn("erase", kinds)                 # erased before writing (0xFF00)
        self.assertIn("valid", kinds)                 # valid-app check (0x0304)
        self.assertEqual(bytes(ecu.written), firmware)   # firmware written after the loader
        start = next(r for r in ecu.routines if r[0] == "start")
        self.assertEqual(start[1], 0x00400000)        # started at the VBF call address
        self.assertTrue(res["written"])


if __name__ == "__main__":
    unittest.main()
