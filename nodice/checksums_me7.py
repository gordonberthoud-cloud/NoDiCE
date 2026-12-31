"""Checksums of a Bosch ME7 (Volvo P2 / P80) flash image, 1 MB or 512 KB.

One table at file 0x1F810 with entries of four little-endian 32-bit numbers:

    start, end (inclusive), sum, ~sum

where ``sum`` is the total of the 16-bit little-endian words from start to
end. The number of entries differs between software versions, so the table
ends where the entries stop making sense. Found by looking at 100+ public ME7
images: nearly all fit exactly. Never tried on a car.

Same functions as nodice.checksums (the P1 ME9.0's), so the pages use either.
"""

import struct

from . import checksums as me9
from .checksums import Block, describe_fixed  # noqa: F401 - the same for both

IMAGE_SIZES = (0x100000, 0x80000)
TABLE = 0x1F810
TABLE_END = 0x20000
ENTRY = 16
MIN_ENTRIES = 8
# The loader can't read these, so a NoDiCE read leaves them 0xFF. A block that
# covers one can't be checked, and is never "corrected".
UNREADABLE = ((0x000000, 0x008000), (0x00E000, 0x010000))
FIX_ROUNDS = 6


def word_sum(data, start, end):
    count = (end - start + 1) // 2
    return sum(struct.unpack_from(f"<{count}H", data, start)) & 0xFFFFFFFF


def _entries(data):
    """The table's entries. One with a wrong ~sum still counts when good ones
    follow it, so a damaged entry can't hide the rest of the table."""
    found, good = [], 0
    for pos in range(TABLE, TABLE_END, ENTRY):
        start, end, stored, inv = struct.unpack_from("<IIII", data, pos)
        if start % 2 or not end % 2 or not start < end < len(data):
            break
        found.append((pos, start, end, stored, inv))
        if (stored ^ inv) == 0xFFFFFFFF:
            good = len(found)
    return found[:good]


def blocks(data):
    blank = [(lo, hi) for lo, hi in UNREADABLE if data[lo:hi] == b"\xFF" * (hi - lo)]
    return [Block("code", where, start, end, stored, inv, word_sum(data, start, end),
                  any(start < hi and end >= lo for lo, hi in blank))
            for where, start, end, stored, inv in _entries(data)]


def problem(data):
    """Plain-English reason this file can't be checked, or None."""
    if len(data) not in IMAGE_SIZES:
        return (f"This file is {len(data):,} bytes. ME7 checksums can only be checked on a full "
                "1 MB (1,048,576 byte) or 512 KB (524,288 byte) file.")
    if len(blocks(data)) < MIN_ENTRIES:
        return ("No ME7 checksum table at 0x01F810. This doesn't look like a Volvo ME7 file, "
                "so NoDiCE won't check or change it.")
    return None


def check(data):
    """{"ok", "problem", "blocks", "unchecked"} for a whole image."""
    why = problem(data)
    found = [] if why else blocks(data)
    return {"ok": why is None and all(b.ok for b in found if not b.unknown), "problem": why,
            "blocks": found, "unchecked": sum(1 for b in found if b.unknown)}


def correct(data):
    """A corrected copy of ``data``; only sum fields are ever changed."""
    if why := problem(data):
        raise ValueError(why)
    out = bytearray(data)
    for _ in range(FIX_ROUNDS):
        for b in blocks(out):
            if not b.unknown:
                calc = word_sum(out, b.start, b.end)
                struct.pack_into("<II", out, b.where + 8, calc, ~calc & 0xFFFFFFFF)
        if all(b.ok for b in blocks(out) if not b.unknown):
            break
    else:
        raise ValueError("The checksums didn't settle, so nothing was saved.")
    before, after = blocks(data), blocks(out)
    allowed = {i for b in after if not b.unknown for i in range(b.where + 8, b.where + 16)}
    if any(out[i] != data[i] and i not in allowed for i in range(len(out))) or \
            [(b.where, b.start, b.end) for b in before] != [(b.where, b.start, b.end) for b in after]:
        raise ValueError("Correcting would change something outside the checksum fields, so nothing was saved.")
    return bytes(out)


def correct_for_flash(data, regions):
    """(image, fixed blocks) for flashing ``data``; see nodice.checksums."""
    return me9.corrected_for(data, regions, check, correct)


def summary(res):
    """One-line result, like nodice.checksums.summary (there is only one table here)."""
    return me9.summary(res).replace(" code + 0 calibration", " checksum")
