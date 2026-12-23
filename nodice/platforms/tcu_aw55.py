"""P1 automatic gearbox control unit (TCM / "TCU", D2 module 0x6E): Aisin AW55-50/51SN.

NEVER TESTED on any TCU. Where the facts come from:

* Memory read, service A7 (24-bit address, 1, size) while the TCU runs normally,
  no bootloader: the old tool's AW55 reader. It was written for P2.
* Flash layout, 0x8000-0x7FFFF in eight blocks through the TCU's own bootloader
  (nothing is uploaded first): the old tool's P1/P2 TCM layout. The first 32 KB
  is the boot area and is never written.
* Live values, service A5 <id> 01: what the volvo-ddd project reads from an AW55
  in a 2005 XC70 (P2). Facts only, no code.
* Checksum: the SAAB 9-3 AW55 TCU, documented by the MIT-licensed openTCM
  project. Whether Volvo's TCU uses the same one is NOT KNOWN (Gordon,
  2026-12-23: work like Saab for now, with a warning).

Pure facts and functions, no car traffic; operations.py does the talking.
"""

import struct
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from ..logging_params import LogParameter

TCM = 0x6E
MODULE = (TCM, "Transmission (TCM)", "hs")

IMAGE_SIZE = 0x80000                        # 512 KB flash
BOOT_END = 0x8000                           # below this: boot area, never written
FLASH_BLOCKS = ((0x08000, 0x10000),) + tuple(
    (a, a + 0x10000) for a in range(0x10000, IMAGE_SIZE, 0x10000))
WHOLE = (0, IMAGE_SIZE)

UNTESTED = ("Reading and flashing a gearbox computer (TCU) with NoDiCE is UNTESTED: nobody has ever "
            "tried it, not on a car and not on a bench.")
CHECKSUM_WARNING = ("NoDiCE uses the checksum method of the Saab version of this TCU. It has never been "
                    "confirmed that Volvo's works the same way.")


# ---- flashing ---------------------------------------------------------------

def flash_chunks(fw, base_address=0, start=None):
    """The eight blocks to write, cut from a loaded file; ValueError (plain
    English) if the file doesn't hold a whole AW55 image."""
    if start is not None:
        raise ValueError("The TCU can only be flashed whole (0x8000-0x7FFFF), not from a start address.")
    if fw.source == "bin":
        size = len(fw.chunks[0][1])
        if base_address != 0 or size != IMAGE_SIZE:
            raise ValueError(
                f"For the AW55 TCU, flash a complete 512 KB (0x{IMAGE_SIZE:X}-byte) .bin that starts at address 0 "
                f"-- this one is 0x{size:X} bytes at 0x{base_address:X}.")
    elif any(a < BOOT_END or a + len(d) > IMAGE_SIZE for a, d in fw.chunks):
        raise ValueError("This .vbf has data outside 0x8000-0x7FFFF, the only part of the AW55 TCU NoDiCE writes.")
    from .p1 import cut_chunks
    chunks = cut_chunks(fw.chunks, FLASH_BLOCKS)
    if chunks is None:
        raise ValueError("This file doesn't fill all of 0x8000-0x7FFFF. All of it gets erased, so the file must "
                         "have all of it.")
    for at in (0, -1):          # the program's start, and the calibration
        if chunks[at][1].count(0xFF) == len(chunks[at][1]):
            raise ValueError(f"0x{chunks[at][0]:X}-0x{chunks[at][0] + len(chunks[at][1]) - 1:X} is empty in this file "
                             "(all FF), so it isn't a complete TCU file. Was the read stopped early?")
    return chunks


# ---- checksum (Saab's method) -------------------------------------------------

CAL_START, CAL_END = 0x70000, 0x80000
_TAIL = 0x7FFE0                             # checksum table: left out of the sum...
_LAST_WORD = 0x7FFFC                        # ...except its last word
CHECKSUM_AT = 0x7FFF4


@dataclass(frozen=True)
class Checksum:
    stored: int
    calc: int

    @property
    def ok(self):
        return self.stored == self.calc


def checksum(image):
    """Saab's calibration checksum over a 512 KB image: the 32-bit total of
    every inverted big-endian word in 0x70000-0x7FFDF plus the one at 0x7FFFC."""
    if len(image) != IMAGE_SIZE:
        raise ValueError("The TCU checksum needs a complete 512 KB file.")
    n = (_TAIL - CAL_START) // 4
    words = struct.unpack_from(f">{n}I", image, CAL_START) + struct.unpack_from(">I", image, _LAST_WORD)
    calc = sum(w ^ 0xFFFFFFFF for w in words) & 0xFFFFFFFF
    return Checksum(struct.unpack_from(">I", image, CHECKSUM_AT)[0], calc)


def corrected(image):
    """A copy of `image` with Saab's checksum written in."""
    out = bytearray(image)
    struct.pack_into(">I", out, CHECKSUM_AT, checksum(image).calc)
    return bytes(out)


def chunks_image(chunks):
    """The 512 KB image these flash blocks sit in (the boot area is FF)."""
    image = bytearray(b"\xFF" * IMAGE_SIZE)
    for a, d in chunks:
        image[a:a + len(d)] = d
    return bytes(image)


# ---- live values ----------------------------------------------------------------

def _u16(at):
    return lambda d: int.from_bytes(d[at:at + 2], "big") if len(d) >= at + 2 else None


def _u8(at, mask=0xFF):
    return lambda d: d[at] & mask if len(d) > at else None


def _ratio(d):
    raw = _u16(0)(d)
    return 0 if raw == 0xFFFF else raw       # FFFF = no ratio (standing still)


# S1..S5 on/off -> gear. R = -1, N/P = 0.
SOLENOID_IDS = (0x06, 0x07, 0x20, 0x21, 0x22)
_GEARS = {0b00000: 0, 0b00101: -1, 0b11100: 1, 0b00100: 2, 0b00110: 3, 0b00010: 4, 0b01010: 5}


def _gear(*replies):
    bits = 0
    for d in replies:
        if not d:
            return None
        bits = (bits << 1) | (1 if d[0] else 0)
    gear = _GEARS.get(bits)
    return None if gear is None else gear & 0xFF


@dataclass(frozen=True)
class Channel:
    """One Logger channel: which A5 replies it needs, and the raw number in them.
    `extract` gets each reply's data, None = not in there (keep the last value)."""
    name: str
    ids: Tuple[int, ...]
    extract: Callable[..., Optional[int]]
    size: int = 1
    signed: bool = False
    factor: float = 1.0
    unit: str = ""
    description: str = ""


CHANNELS = [
    Channel("TCU gear", SOLENOID_IDS, _gear, signed=True,
            description="Worked out from shift solenoids S1-S5. R = -1, N/P = 0. Keeps the last gear while a "
                        "pattern isn't a known gear (mid-shift)."),
    Channel("TCU selector", (0x01,), _u8(1, 0x03), description="Gear lever: 0 = P, 1 = R, 2 = N, 3 = D."),
    Channel("TCU gear ratio", (0x93,), _ratio, size=2, factor=0.001, description="0 = no ratio (standing still)."),
    Channel("TCU fluid temperature", (0x0C,), _u16(2), size=2, signed=True, unit="\u00b0C"),
    Channel("TCU engine torque", (0x15,), _u16(2), size=2, signed=True, unit="raw",
            description="Unit not documented, probably Nm."),
    Channel("TCU torque reduction", (0x15,), _u16(0), size=2, signed=True, unit="raw",
            description="Unit not documented, probably Nm."),
    Channel("TCU line pressure solenoid SLT", (0xB2,), _u16(0), size=2, signed=True, unit="raw",
            description="Solenoid current, unit not documented, probably mA."),
    Channel("TCU shift pressure solenoid SLS", (0xB3,), _u16(0), size=2, signed=True, unit="raw",
            description="Solenoid current, unit not documented, probably mA."),
    Channel("TCU lock-up solenoid SLU", (0xB4,), _u16(0), size=2, signed=True, unit="raw",
            description="Solenoid current, unit not documented, probably mA."),
] + [Channel(f"TCU solenoid S{n}", (i,), _u8(0), description="1 = on.") for n, i in enumerate(SOLENOID_IDS, 1)]

BY_NAME = {c.name: c for c in CHANNELS}
SLOW_IDS = {0x0C}                           # fluid temperature: once a second is plenty


def log_parameters():
    """Fresh Logger rows for the TCU's live values. `addr` holds the A5 id."""
    return [LogParameter(name=c.name, addr=c.ids[0], size=c.size, is_signed=c.signed, factor=c.factor, unit=c.unit,
                         description=(c.description + " From a 2005 XC70 (P2); never tested on P1.").strip(),
                         match="P2 car", kind="tcu") for c in CHANNELS]


def live_request(local_id):
    """(request_id, params) for d2.request.process; the reply data starts after the id."""
    return [0xA5, local_id], [0x01]
