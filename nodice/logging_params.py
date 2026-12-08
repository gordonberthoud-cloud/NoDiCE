"""Logging parameter definitions (the .ecu / variables file).

Ported from LogParameter.cpp / LogParameters.cpp. The file is a CSV with these
columns (extra columns ignored, missing ones defaulted):

    Name, Address, Size, DataType, Bitmask, Unit, Signed, I, Factor, Offset, Comment

`Address` and `Bitmask` are hex. `DataType` is "f" for IEEE float else integer.
`I` means inverse conversion (factor / (value + offset)). `formatValue` turns a
raw integer read from the ECU into the real-world number.
"""

import csv
import struct
from dataclasses import dataclass


@dataclass
class LogParameter:
    name: str
    addr: int
    size: int = 1
    data_type: str = "int"       # "int" or "float"
    bitmask: int = 0
    unit: str = ""
    is_signed: bool = False
    is_inverse: bool = False
    factor: float = 1.0
    offset: float = 0.0
    description: str = ""
    enabled: bool = True
    source_addr: int = None      # address in the A2L it came from (None: typed in by hand)
    match: str = ""              # "manual" (typed in), "as A2L", or how sure the cross-reference is

    def format_value(self, raw):
        """Convert a raw integer (as read from the ECU) to the real value."""
        if self.data_type == "float":
            value = struct.unpack("<f", struct.pack("<I", raw & 0xFFFFFFFF))[0]
        else:
            v = raw
            if self.bitmask:
                v &= self.bitmask
            if self.is_signed:
                bits = self.size * 8
                sign = 1 << (bits - 1)
                if v & sign:
                    v -= 1 << bits
            value = float(v)
        if self.is_inverse:
            denom = value + self.offset
            return self.factor / denom if denom != 0 else 0.0
        return value * self.factor + self.offset


def clash(new, existing):
    """The parameter in `existing` that reads the same RAM as `new`, or None.

    Two parameters clash when their byte ranges overlap. The one exception
    (Gordon, 2026-12-08) is single-bit flags: several flags may share an
    address as long as each reads different bits: same address and size, both
    have a bitmask, and the masks don't overlap.
    """
    lo, hi = new.addr, new.addr + max(1, new.size)
    for old in existing:
        if old is new:
            continue
        if not (old.addr < hi and lo < old.addr + max(1, old.size)):
            continue
        if (new.addr == old.addr and max(1, new.size) == max(1, old.size)
                and new.bitmask and old.bitmask and not (new.bitmask & old.bitmask)):
            continue
        return old
    return None


def clash_text(new, old):
    return (f"{new.name} reads the same RAM as {old.name} (0x{old.addr:06X}), which is already in "
            "the list. Each address can only be logged once (except bit flags on different bits).")


def _to_int(text, default=0):
    text = (text or "").strip()
    if not text:
        return default
    try:
        return int(text, 16) if text.lower().startswith("0x") else int(text, 16)
    except ValueError:
        try:
            return int(text, 10)
        except ValueError:
            return default


def _to_float(text, default=0.0):
    try:
        return float((text or "").strip())
    except ValueError:
        return default


CSV_COLUMNS = ["Name", "Address", "Size", "DataType", "Bitmask", "Unit",
               "Signed", "I", "Factor", "Offset", "Comment", "SourceAddress", "Match"]


def save_parameters(path, params):
    """Write parameters back to a CSV .ecu file (round-trips load_parameters).

    Disabled parameters get a `#DISABLED ` name prefix, matching the old UI's
    persistence convention.
    """
    with open(path, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_COLUMNS)
        for p in params:
            name = p.name if p.enabled else f"#DISABLED {p.name}"
            writer.writerow([
                name, f"0x{p.addr:X}", p.size,
                "f" if p.data_type == "float" else "",
                f"0x{p.bitmask:X}", p.unit,
                1 if p.is_signed else 0, 1 if p.is_inverse else 0,
                p.factor, p.offset, p.description,
                f"0x{p.source_addr:X}" if p.source_addr is not None else "", p.match,
            ])


def load_parameters(path):
    """Load a list of LogParameter from a CSV .ecu/variables file.

    `#DISABLED` at the start of a Name marks a parameter the user turned off
    (the old UI's convention); we keep it, just not enabled.
    """
    params = []
    with open(path, newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            row = { (k or "").strip(): (v or "") for k, v in row.items() }
            name = row.get("Name", "").strip()
            if not name:
                continue
            enabled = True
            if name.startswith("#DISABLED"):
                enabled = False
                name = name[len("#DISABLED"):].lstrip(" #")
            data_type = "float" if row.get("DataType", "").strip().lower() == "f" else "int"
            params.append(
                LogParameter(
                    name=name,
                    addr=_to_int(row.get("Address"), 0),
                    size=int(_to_float(row.get("Size"), 1)) or 1,
                    data_type=data_type,
                    bitmask=_to_int(row.get("Bitmask"), 0),
                    unit=row.get("Unit", "").strip(),
                    is_signed=_to_float(row.get("Signed"), 0) > 0,
                    is_inverse=_to_float(row.get("I"), 0) > 0,
                    factor=_to_float(row.get("Factor"), 1.0),
                    offset=_to_float(row.get("Offset"), 0.0),
                    description=row.get("Comment", "").strip(),
                    enabled=enabled,
                    source_addr=_to_int(row.get("SourceAddress"), 0) if (row.get("SourceAddress") or "").strip() else None,
                    match=(row.get("Match") or "").strip(),
                )
            )
    return params


def duplicates(params):
    """Split a loaded list into (kept, dropped, clashes) under the no-duplicates
    rule. `dropped`: a later row with the SAME name and RAM as an earlier one
    (a label added twice) - removed. `clashes`: (row, earlier) pairs with
    different names reading the same RAM - kept, but reported."""
    kept, dropped, clashes = [], [], []
    for p in params:
        old = clash(p, kept)
        if old is not None and old.name == p.name:
            dropped.append(p)
            continue
        if old is not None:
            clashes.append((p, old))
        kept.append(p)
    return kept, dropped, clashes


def _close(a, b):
    return abs(float(a) - float(b)) <= 1e-6 * max(1.0, abs(float(a)), abs(float(b)))


def a2l_corrections(params, a2l, keep=("manual", "edited"), apply=True):
    """Make each parameter read its label the way the A2L says (size, signed,
    float, bitmask, factor, offset). Rows marked `keep` (typed in or edited by
    hand) are left alone. Returns what differs, [(name, field, old, new), ...],
    and (with apply=True) fixes those rows in place.

    Why: an older .ecu can carry wrong settings, e.g. misopl1_w saved as
    Signed although the A2L says UWORD, which halves its range (~50% cap).
    Address matching used to keep those settings untouched."""
    from .a2l import split_index
    changes = []
    for p in params:
        if p.match in keep:
            continue
        m = a2l.get(p.name)
        if m is None:
            base, idx = split_index(p.name)
            m = a2l.get(base) if idx is not None else None
        if m is None:
            continue
        want = m.to_parameter()
        dtype = "float" if want.data_type == "float" else "int"
        for field, old, new, same in (
                ("Size", p.size, want.size, p.size == want.size),
                ("Signed", "yes" if p.is_signed else "no", "yes" if want.is_signed else "no",
                 bool(p.is_signed) == bool(want.is_signed)),
                ("Type", p.data_type or "int", dtype, (p.data_type or "int") == dtype),
                ("Bitmask", f"0x{p.bitmask:X}", f"0x{want.bitmask:X}", p.bitmask == want.bitmask),
                ("Factor", f"{p.factor:g}", f"{want.factor:g}", _close(p.factor, want.factor)),
                ("Offset", f"{p.offset:g}", f"{want.offset:g}", _close(p.offset, want.offset))):
            if not same:
                changes.append((p.name, field, old, new))
        if apply and any(c[0] == p.name for c in changes):
            p.size, p.is_signed, p.data_type = want.size, want.is_signed, dtype
            p.bitmask, p.factor, p.offset = want.bitmask, want.factor, want.offset
    return changes
