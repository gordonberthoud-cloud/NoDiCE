"""VAG flash helpers: Bosch + LZSS (de)compression round-trips and prepare_chunks."""

import os
import random
import unittest

from nodice.platforms import vag_flash


def _samples():
    r = random.Random(7)
    return [
        b"",
        b"\x00" * 100,                               # one long run
        b"ABCABCABCABC",                             # short repeats (LZSS matches)
        bytes(r.randbytes(1500)),                    # incompressible
        (b"\xFF" * 300 + bytes(range(256)) + b"\x00" * 2000 + b"hello world" * 40),
        bytes(r.getrandbits(8) if r.random() > 0.3 else 0x5A for _ in range(2500)),
    ]


class Bosch(unittest.TestCase):
    def test_round_trip(self):
        for s in _samples():
            self.assertEqual(vag_flash.bosch_decompress(vag_flash.bosch_compress(s)), s)

    def test_header_and_trailer(self):
        out = vag_flash.bosch_compress(b"\x00" * 50 + b"xy")
        self.assertEqual(out[:2], b"\x1A\x01")
        self.assertEqual(out[-5], 0xC0)             # checksum marker
        self.assertEqual(int.from_bytes(out[-3:], "big"), (ord("x") + ord("y")) & 0xFFFFFF)

    def test_long_run_is_shorter(self):
        out = vag_flash.bosch_compress(b"\x00" * 10000)
        self.assertLess(len(out), 100)              # a 10 KB run packs tiny

    def test_bad_input_rejected(self):
        with self.assertRaises(ValueError):
            vag_flash.bosch_decompress(b"not bosch at all")
        corrupt = bytearray(vag_flash.bosch_compress(b"\x11" * 20))
        corrupt[-1] ^= 0xFF                         # break the trailer checksum
        with self.assertRaises(ValueError):
            vag_flash.bosch_decompress(bytes(corrupt))


class Lzss(unittest.TestCase):
    def test_round_trip(self):
        for s in _samples():
            self.assertEqual(vag_flash.lzss_decompress(vag_flash.lzss_compress(s)), s)

    def test_repeats_compress(self):
        out = vag_flash.lzss_compress(b"ABCD" * 500)
        self.assertLess(len(out), 500)


class Prepare(unittest.TestCase):
    def test_returns_chunks_unchanged_with_a_note(self):
        chunks = [(0, b"\x01\x02\x03"), (0x1000, b"\xAA" * 16)]
        out, notes = vag_flash.prepare_chunks(chunks)
        self.assertEqual(out, chunks)
        self.assertTrue(any("checksum" in n.lower() for n in notes))


if __name__ == "__main__":
    unittest.main()
