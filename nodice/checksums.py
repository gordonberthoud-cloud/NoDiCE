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

import os
import shutil
import struct
import tempfile

IMAGE_SIZE = 0x200000
CODE_TABLE = (0x0A0000, 0x0A0360)
CAL_SCAN = (0x1C2000, 0x1E0000)
CAL_CPU_BASE = 0x400000
ENTRY = 16
# Areas the ME9.0 bootloader can't read. A NoDiCE "whole flash" read leaves
# them 0xFF; a block that covers such a blank area can't be checked (its real
# bytes are in the ECU, not the file) and is never "corrected".
UNREADABLE = ((0x000000, 0x020000), (0x090000, 0x0A0000))
FIX_ROUNDS = 6  # a block can include a table entry, so settle in a few passes


class Block:
    __slots__ = ("table", "where", "start", "end", "stored", "stored_inv", "calc", "unknown")

    def __init__(self, table, where, start, end, stored, stored_inv, calc, unknown=False):
        self.table, self.where = table, where
        self.start, self.end = start, end
        self.stored, self.stored_inv, self.calc = stored, stored_inv, calc
        self.unknown = unknown

    @property
    def ok(self):
        return self.stored == self.calc and self.stored_inv == (~self.calc & 0xFFFFFFFF)

    def describe(self):
        state = "not checked (covers an area the file doesn't have)" if self.unknown else \
            ("OK" if self.ok else "WRONG")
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


def blank_areas(data):
    """The unreadable areas that are all 0xFF in this file (i.e. weren't read)."""
    return [(lo, hi) for lo, hi in UNREADABLE
            if hi <= len(data) and data[lo:hi] == b"\xFF" * (hi - lo)]


def blocks(data):
    """Every checksum block in the image, code table first."""
    blank = blank_areas(data)
    out = []
    for table, entries in (("code", _code_entries(data)), ("calibration", _cal_entries(data))):
        for where, start, end, stored, inv in entries:
            unknown = any(start < hi and end >= lo for lo, hi in blank)
            out.append(Block(table, where, start, end, stored, inv, word_sum(data, start, end), unknown))
    return out


EXTRA_TAIL = 0x1000   # BDM dumps (.bdc) carry a small block of extra data after the 2 MB flash


def _flash_part(data):
    """The 2 MB flash image inside `data` (a .bdc's trailing extra data is left out)."""
    if IMAGE_SIZE < len(data) <= IMAGE_SIZE + EXTRA_TAIL:
        return data[:IMAGE_SIZE]
    return data


def problem(data):
    """Plain-English reason this file can't be checked, or None."""
    data = _flash_part(data)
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
    found = [] if why else blocks(_flash_part(data))
    return {"ok": why is None and all(b.ok for b in found if not b.unknown), "problem": why,
            "blocks": found, "unchecked": sum(1 for b in found if b.unknown)}


def summary(res):
    """One-line result. Blocks over areas the file doesn't have are counted as
    "not checked", never as wrong: correcting never touches them."""
    found = res["blocks"]
    code = sum(1 for b in found if b.table == "code")
    cal = len(found) - code
    bad = sum(1 for b in found if not b.unknown and not b.ok)
    unchecked = sum(1 for b in found if b.unknown)
    text = f"{code} code + {cal} calibration blocks: "
    text += f"{bad} WRONG" if bad else "ALL OK"
    if unchecked:
        text += (f" ({unchecked} not checked: they cover areas the file doesn't have, "
                 "which flashing doesn't touch -- leave them as they are)")
    return text


def correct(data):
    """Return a corrected copy of ``data`` (the original is never changed).

    Raises ValueError if the layout isn't recognised, if the sums don't settle,
    or if anything other than a sum field would change.
    """
    why = problem(data)
    if why:
        raise ValueError(why)
    tail = bytes(data[IMAGE_SIZE:])          # a .bdc's extra data is kept as it was
    data = _flash_part(data)
    out = bytearray(data)
    for _ in range(FIX_ROUNDS):
        for b in blocks(out):
            if b.unknown:
                continue
            calc = word_sum(out, b.start, b.end)
            struct.pack_into(">II", out, b.where + 8, calc, ~calc & 0xFFFFFFFF)
        if all(b.ok for b in blocks(out) if not b.unknown):
            break
    else:
        raise ValueError("The checksums didn't settle, so nothing was saved.")
    allowed = set()
    for b in blocks(out):
        if not b.unknown:
            allowed.update(range(b.where + 8, b.where + 16))
    stray = next((i for i in range(len(out)) if out[i] != data[i] and i not in allowed), None)
    if stray is not None:
        raise ValueError(f"Correcting would change a byte outside the checksum fields (0x{stray:06X}), "
                         "so nothing was saved.")
    if blocks(out) and [(b.where, b.start, b.end) for b in blocks(out)] != \
            [(b.where, b.start, b.end) for b in blocks(data)]:
        raise ValueError("The checksum tables changed shape while correcting, so nothing was saved.")
    return bytes(out) + tail


def correct_for_flash(data, regions):
    """(image, fixed blocks) for flashing ``data``, with wrong checksums corrected.

    ``regions`` are the [start, end) areas this flash writes. ``data`` itself is
    never changed; when nothing is wrong it comes back as it is with no blocks.

    Raises ValueError, in plain English, when the result couldn't be trusted:
    the file isn't recognised, the sums can't be corrected, or a corrected block
    isn't completely inside what this flash writes. In that last case the ECU
    would keep its own bytes (or its own old sum) for part of the block, so the
    corrected sum could still be wrong in the car.
    """
    return corrected_for(data, regions, check, correct)


def corrected_for(data, regions, check, correct):
    """The work of correct_for_flash, with one ECU's own check and correct."""
    before = check(data)
    if before["problem"]:
        raise ValueError(before["problem"])
    if before["ok"]:
        return bytes(data), []
    fixed = correct(data)
    after = check(fixed)
    if not after["ok"]:
        raise ValueError("The checksums are still wrong after correcting them.")
    changed = [b for b in after["blocks"]
               if fixed[b.where + 8:b.where + 16] != data[b.where + 8:b.where + 16]]

    outside = [b for b in changed
               if not (_all_written(b.where + 8, b.where + 16, regions)
                       and _all_written(b.start, b.end + 1, regions))]
    if outside:
        raise ValueError(
            "These checksum blocks are wrong, and this flash doesn't write all of what they cover, so "
            "correcting them here wouldn't make them right in the ECU:\n\n"
            + "\n".join(f"  0x{b.start:06X}-0x{b.end:06X}" for b in outside))
    return fixed, changed


def _all_written(lo, hi, regions):
    """True if [lo, hi) is covered by the written regions together."""
    for a, b in sorted(regions):
        if a <= lo < b:
            lo = b
        if lo >= hi:
            return True
    return lo >= hi


class CorrectedCopy:
    """The corrected image as a temporary file, so flashing uses exactly the
    same path as any other file. `remove()` deletes it afterwards."""

    def __init__(self, image, original_path):
        self.folder = tempfile.mkdtemp(prefix="NoDiCE-flash-")
        self.path = os.path.join(self.folder, os.path.basename(original_path))
        try:
            with open(self.path, "wb") as fh:
                fh.write(image)
            with open(self.path, "rb") as fh:
                if fh.read() != image:
                    raise OSError("The corrected copy didn't save properly, so nothing was flashed.")
        except BaseException:
            self.remove()
            raise

    def remove(self):
        shutil.rmtree(self.folder, ignore_errors=True)


def describe_fixed(blocks_):
    """One line per corrected block, for the log and the confirm question."""
    return [f"0x{b.start:06X}-0x{b.end:06X} ({b.table})  now {b.stored:08X}" for b in blocks_]
