"""Checksums of a Subaru Denso SH7058 (2008+ CAN) 1 MB flash image.

The ECU checks a table of ranges at start-up; a wrong one can stop it running,
so a modified file must be corrected before flashing.

The table sits at file offset 0xFFB80. Each entry is three big-endian 32-bit
numbers:

    start, end, stored

where the checked range is [start, end) (end is the first byte past it) and
``stored`` = (0x5AA5A55A - sum) & 0xFFFFFFFF, ``sum`` being the 32-bit total of
the big-endian 32-bit words of the range. An entry whose start/end fall outside
the 1 MB image, or with end <= start, ends the table.

Measured on the stock AE5L500L and AE5L600L files and on a series of tuned
AE5L600L revisions (11 entries each, all verifying). The 0x5AA5A55A constant is
the same one the reflashing kernel uses for its upload payload. This is an
independent implementation from that description; no third-party code is used.
"""

import struct

IMAGE_SIZE = 0x100000
TABLE_ADDR = 0xFFB80
CONST = 0x5AA5A55A
ENTRY = 12
MAX_ENTRIES = 32


def _word_sum(data, start, end):
    total = 0
    for i in range(start, end, 4):
        total += int.from_bytes(data[i:i + 4], "big")
    return total & 0xFFFFFFFF


class Entry:
    __slots__ = ("where", "start", "end", "stored", "calc")

    def __init__(self, where, start, end, stored, calc):
        self.where, self.start, self.end = where, start, end
        self.stored, self.calc = stored, calc

    @property
    def ok(self):
        return self.stored == self.calc

    def describe(self):
        return (f"entry @0x{self.where:05X}  0x{self.start:05X}-0x{self.end:05X}  "
                f"stored 0x{self.stored:08X}  calc 0x{self.calc:08X}  "
                f"{'OK' if self.ok else 'WRONG'}")


def entries(data):
    """The checksum entries found in the table, each with its computed value."""
    if len(data) < IMAGE_SIZE:
        raise ValueError(f"a Subaru SH7058 image is {IMAGE_SIZE} bytes; this is {len(data)}")
    out = []
    pos = TABLE_ADDR
    for _ in range(MAX_ENTRIES):
        start, end, stored = struct.unpack(">III", data[pos:pos + ENTRY])
        if end <= start or start >= IMAGE_SIZE or end > IMAGE_SIZE:
            break
        calc = (CONST - _word_sum(data, start, end)) & 0xFFFFFFFF
        out.append(Entry(pos, start, end, stored, calc))
        pos += ENTRY
    return out


def check(data):
    """(ok, entries): ok is True when every entry's stored value is right."""
    es = entries(data)
    return (bool(es) and all(e.ok for e in es)), es


def problem(data):
    """A one-line reason the file would be refused, or None if it's fine."""
    ok, es = check(data)
    if not es:
        return "no Subaru checksum table found at 0x%05X" % TABLE_ADDR
    if not ok:
        bad = sum(1 for e in es if not e.ok)
        return f"{bad} of {len(es)} checksum entries are wrong"
    return None


def correct(data):
    """Return a copy with every checksum entry's stored value put right.

    A table entry can itself lie inside a checked range, so settle in a few
    passes until nothing changes.
    """
    out = bytearray(data)
    for _ in range(6):
        changed = False
        for e in entries(out):
            if e.stored != e.calc:
                struct.pack_into(">I", out, e.where + 8, e.calc)
                changed = True
        if not changed:
            break
    return bytes(out)


def summary(data):
    ok, es = check(data)
    lines = [e.describe() for e in es]
    lines.append("All Subaru checksums OK." if ok else "Some Subaru checksums are WRONG (fix before flashing).")
    return "\n".join(lines)
