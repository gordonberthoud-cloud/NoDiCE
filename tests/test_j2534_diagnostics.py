"""Adapter-loading diagnostics -- run on any OS, no real adapter needed."""

import os
import struct
import tempfile
import unittest

from nodice.j2534 import J2534Error, J2534Library
from nodice.j2534.dllinfo import dll_bits, process_bits
from nodice.j2534.registry import InstalledDevice


def _fake_pe(path, machine):
    """Write the minimum PE header dll_bits() reads."""
    pe_offset = 0x80
    data = bytearray(pe_offset + 6)
    data[0:2] = b"MZ"
    data[0x3C:0x40] = struct.pack("<I", pe_offset)
    data[pe_offset:pe_offset + 4] = b"PE\0\0"
    data[pe_offset + 4:pe_offset + 6] = struct.pack("<H", machine)
    with open(path, "wb") as fh:
        fh.write(bytes(data))


class DllBits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _path(self, name):
        return os.path.join(self.tmp, name)

    def test_32_and_64(self):
        _fake_pe(self._path("a.dll"), 0x014C)
        _fake_pe(self._path("b.dll"), 0x8664)
        self.assertEqual(dll_bits(self._path("a.dll")), 32)
        self.assertEqual(dll_bits(self._path("b.dll")), 64)

    def test_not_pe_or_missing(self):
        with open(self._path("x.dll"), "wb") as fh:
            fh.write(b"not a dll at all")
        self.assertIsNone(dll_bits(self._path("x.dll")))
        self.assertIsNone(dll_bits(self._path("missing.dll")))

    def test_process_bits(self):
        self.assertIn(process_bits(), (32, 64))


class LoadDiagnostics(unittest.TestCase):
    def test_missing_driver_file(self):
        with self.assertRaises(J2534Error) as cm:
            J2534Library(os.path.join(tempfile.mkdtemp(), "nope.dll")).load()
        self.assertIn("missing", str(cm.exception))

    def test_bitness_mismatch_is_explained(self):
        other = 32 if process_bits() == 64 else 64
        path = os.path.join(tempfile.mkdtemp(), "driver.dll")
        _fake_pe(path, 0x014C if other == 32 else 0x8664)
        with self.assertRaises(J2534Error) as cm:
            J2534Library(path).load()
        msg = str(cm.exception)
        self.assertIn(f"{other}-bit", msg)
        self.assertIn(f"{process_bits()}-bit", msg)


class ErrorText(unittest.TestCase):
    def test_code_name_detail_and_hint(self):
        msg = str(J2534Error("PassThruOpen failed", code=0x08, detail="No device"))
        self.assertIn("0x08", msg)
        self.assertIn("ERR_DEVICE_NOT_CONNECTED", msg)
        self.assertIn("No device", msg)
        self.assertIn("USB", msg)

    def test_unknown_code_still_shown(self):
        self.assertIn("0x7E", str(J2534Error("x failed", code=0x7E)))


class DeviceLabel(unittest.TestCase):
    def test_label_and_loadable(self):
        d = InstalledDevice("MongoosePro JLR", "Drew Technologies Inc.", "C:/x.dll", "k", bits=32)
        self.assertIn("32-bit driver", d.label)
        self.assertEqual(d.loadable, process_bits() == 32)
        self.assertTrue(InstalledDevice("n", "v", "p", "k").loadable)  # unknown bits -> try it


if __name__ == "__main__":
    unittest.main()


class StaleDrivers(unittest.TestCase):
    def test_missing_dll_detected(self):
        import tempfile
        real = tempfile.NamedTemporaryFile(suffix=".dll", delete=False).name
        ok = InstalledDevice(name="A", vendor="V", function_library=real, registry_key="k")
        gone = InstalledDevice(name="B", vendor="V", function_library=r"C:\nope\gone.dll", registry_key="k")
        self.assertFalse(ok.missing)
        self.assertTrue(gone.missing)
