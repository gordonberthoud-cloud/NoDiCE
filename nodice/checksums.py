"""Checksums of a full 2 MB Bosch ME9.0 (Volvo P1) flash image.

The ECU checks two tables at start-up. If either one is wrong the engine
won't start, so every modified file must be corrected before flashing.

Both tables use the same 16-byte entry, four big-endian 32-bit numbers:

    start, end (inclusive), sum, ~sum

where ``sum`` is the 32-bit total of the 16-bit big-endian words from start
to end, and the fourth number is its bitwise complement.

1. The **code table** sits at file 0x0A0000 and has one entry after another
   until an entry stops making sense. Its addresses are file offsets.
2. The **calibration table** lives inside the calibration (on SW P010D600 at
   0x1CA9E0, six entries) and moves between software versions, so it is found
   by its shape: a run of entries whose addresses fall in the calibration and
   whose sum/~sum fields are complements. Its addresses are CPU addresses,
   which are file offsets + 0x400000.

Source: the description in prometey1982/VolvoTools issue #16 and the
ahmadbarbari/VolvoTools ME9_P1 notes (verified on a 2008 C30 and on files
from other P1 / Ford ME9.0C software). This is an independent implementation
from that description.
"""

import struct

IMAGE_SIZE = 0x200000
CODE_TABLE = (0x0A0000, 0x0A0360)
CAL_SCAN = (0x1C2000, 0x1E0000)
CAL_CPU_BASE = 0x400000
ENTRY = 16
FIX_ROUNDS = 6  # a block can include a table entry, so settle in a few passes


class Block:
    __slots__ = ("table", "where", "start", "end", "stored", "stored_inv", "calc")

    def __init__(self, table, where, start, end, stored, stored_inv, calc):
        self.table, self.where = table, where
        self.start, self.end = start, end
        self.stored, self.stored_inv, self.calc = stored, stored_inv, calc

    @property
    def ok(self):
        return self.stored == self.calc and self.stored_inv == (~self.calc & 0xFFFFFFFF)

    def describe(self):
        state = "OK" if self.ok else "WRONG"
        return (f"{self.table:<11} entry @0x{self.where:06X}  0x{self.start:06X}-0x{self.end:06X}  "
                f"stored {self.stored:08X}  should be {self.calc:08X}  {state}")


def word_sum(data, start, end):
    """32-bit total of the big-endian 16-bit words in [start, end] (inclusive)."""
    count = (end - start + 1) // 2
    return sum(struct.unpack_from(f">{count}H", data, start)) & 0xFFFFFFFF


def _code_entries(data):
    pos = CODE_TABLE[0]
    while pos < CODE_TABLE[1]:
        start, end, stored, inv = struct.unpack_from(">IIII", data, pos)
        if start >= len(data) or end >= len(data) or end < start:
            break
        yield pos, start, end, stored, inv
        pos += ENTRY


def _cal_entry(data, pos):
    start, end, stored, inv = struct.unpack_from(">IIII", data, pos)
    lo, hi = CAL_SCAN[0] + CAL_CPU_BASE, CAL_SCAN[1] + CAL_CPU_BASE
    if (lo <= start < end < hi and (end - start + 1) % 2 == 0
            and end - start >= 0xFF and (stored ^ inv) == 0xFFFFFFFF):
        return start - CAL_CPU_BASE, end - CAL_CPU_BASE, stored, inv
    return None


def find_cal_table(data):
    """(file offset, entry count) of the calibration table, or None.

    Found by shape, not by whether its sums are right, so it is still found
    after the maps were edited. The longest run of 3+ entries wins.
    """
    best = None
    pos = CAL_SCAN[0]
    while pos < CAL_SCAN[1] - ENTRY:
        n = 0
        while pos + ENTRY * (n + 1) <= CAL_SCAN[1] and _cal_entry(data, pos + ENTRY * n):
            n += 1
        if n >= 3 and (best is None or n > best[1]):
            best = (pos, n)
        pos += ENTRY * n if n else 1
    return best


def _cal_entries(data):
    found = find_cal_table(data)
    if not found:
        return
    pos, n = found
    for k in range(n):
        where = pos + ENTRY * k
        start, end, stored, inv = _cal_entry(data, where)
        yield where, start, end, stored, inv


def blocks(data):
    """Every checksum block in the image, code table first."""
    out = []
    for table, entries in (("code", _code_entries(data)), ("calibration", _cal_entries(data))):
        for where, start, end, stored, inv in entries:
            out.append(Block(table, where, start, end, stored, inv, word_sum(data, start, end)))
    return out


def problem(data):
    """Plain-English reason this file can't be checked, or None."""
    if len(data) != IMAGE_SIZE:
        return (f"This file is {len(data):,} bytes. Checksums can only be checked on a full "
                f"2 MB ({IMAGE_SIZE:,} byte) P1 ME9.0 read.")
    found = blocks(data)
    if not any(b.table == "code" for b in found):
        return ("No code checksum table at 0x0A0000. This doesn't look like a P1 ME9.0 file, "
                "so NoDiCE won't check or change it.")
    if not any(b.table == "calibration" for b in found):
        return ("Couldn't find the calibration checksum table. This software version may store it "
                "differently, so NoDiCE won't check or change it.")
    return None


def check(data):
    """{"ok", "problem", "blocks"} for a whole image."""
    why = problem(data)
    found = [] if why else blocks(data)
    return {"ok": why is None and all(b.ok for b in found), "problem": why, "blocks": found}


def correct(data):
    """Return a corrected copy of ``data`` (the original is never changed).

    Raises ValueError if the layout isn't recognised, if the sums don't settle,
    or if anything other than a sum field would change.
    """
    why = problem(data)
    if why:
        raise ValueError(why)
    out = bytearray(data)
    for _ in range(FIX_ROUNDS):
        for b in blocks(out):
            calc = word_sum(out, b.start, b.end)
            struct.pack_into(">II", out, b.where + 8, calc, ~calc & 0xFFFFFFFF)
        if all(b.ok for b in blocks(out)):
            break
    else:
        raise ValueError("The checksums didn't settle, so nothing was saved.")
    allowed = set()
    for b in blocks(out):
        allowed.update(range(b.where + 8, b.where + 16))
    stray = next((i for i in range(len(out)) if out[i] != data[i] and i not in allowed), None)
    if stray is not None:
        raise ValueError(f"Correcting would change a byte outside the checksum fields (0x{stray:06X}), "
                         "so nothing was saved.")
    if blocks(out) and [(b.where, b.start, b.end) for b in blocks(out)] != \
            [(b.where, b.start, b.end) for b in blocks(data)]:
        raise ValueError("The checksum tables changed shape while correcting, so nothing was saved.")
    return bytes(out)
