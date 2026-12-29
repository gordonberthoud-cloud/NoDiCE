"""Bosch ME7 engine ECU on the Volvo P2 (S60, V70, S80, XC90...) and P80.

NEVER TRIED ON A CAR. Everything here comes from disassembling the ECU's own
bootloader (in public ME7 images) and the Volvo loader the old tool carried
(part 30653257), plus the old tool's own steps. It is kept apart from the P1
ME9.0 code on purpose: another processor, another loader, other addresses.

The ECU's own bootloader (flash 0x0-0x7FFF) only gives access to its RAM, so
reading and writing the flash both need the loader. The loader:
  * reads with 0x9C + 0xB4, like the P1 one. It has NO 0xBC read command, though
    the old tool's ME7 reader used that;
  * answers "sum 0" for an address it won't give, instead of staying silent, so
    NoDiCE must never ask outside the areas below;
  * erases only at 0x8000, and that wipes everything it can write;
  * never touches 0x0-0x7FFF, so a failed flash can always be done again.

The ECU starts its software only when the word at 0x8000 is a jump and the
word at the "marker" holds 0x8383. After an erase neither is there, and it
waits in its bootloader. NoDiCE writes the end, with the marker, last.
"""

import os
import re

from ..formats import load_firmware
from ..protocols.d2 import bootloader as bl
from . import p1

PLATFORMS = ("P2", "P2_250", "P80")
ECM = p1.ECM_ADDRESS                    # 0x7A, the same address as on P1
SBL_PATH = os.path.join(os.path.dirname(p1.ME9_SBL_PATH), "p2_me7_sbl.vbf")
SBL_ADDRESS = 0x31C000

ERASE_ALL = 0x8000
SMALL, FULL = 0x80000, 0x100000         # the two flash sizes
MARKERS = {FULL: 0xFFFFE, SMALL: 0x7FFEE}
MARKER = b"\x83\x83"
STARTS = (b"\xFA\x00", b"\xEA\x00")     # a jump, the first word of the program
TAIL = 0x100                            # written last, on its own: it holds the marker
START_CHOICES = (("0x008000 - whole program and maps (boot area left alone)", ERASE_ALL),)

# Text in the image that names the software family, and what CAN speed it runs at.
_FAMILY = re.compile(rb"ME ?7(?:\.0\.1|\.0|_500)")
FAMILY_AREA = (0x18300, 0x18900)     # where nearly all have it; the few others only cost a check
SPEEDS = {"ME7.0": 250000, "ME7.0.1": 250000, "ME7_500": 500000}


def is_me7(platform, ecu_addr=ECM):
    """Is this the ME7 engine ECU?"""
    return platform in PLATFORMS and ecu_addr == ECM


def is_loader(sbl):
    return sbl is not None and sbl.call == SBL_ADDRESS


def flash_regions(size=FULL):
    """The [start, end) areas the loader can read and write. (0xE000-0xFFFF isn't flash to the ECU:
    its own RAM and registers are there.)"""
    return ((0x8000, 0xE000), (0x10000, size))


def range_problem(start, size):
    """Plain-English reason the loader can't read this range, or None."""
    if size <= 0:
        return "Size must be more than 0."
    end = start + size
    if any(lo <= start and end <= hi for lo, hi in flash_regions()):
        return None
    return (f"The ME7 bootloader only gives access to 0x8000-0xDFFF and 0x10000-0xFFFFF. 0x{start:X}-0x{end - 1:X} "
            "isn't inside one of those (0x0-0x7FFF is the ECU's own boot area).")


# ---- what's in a file ---------------------------------------------------------------

def family(data):
    """"ME7.0", "ME7.0.1" or "ME7_500" from the text in the software, or None."""
    found = _FAMILY.search(bytes(data))
    return found.group().decode().replace(" ", "") if found else None


def image_problem(data):
    """Plain-English reason this isn't a complete ME7 image, or None."""
    if len(data) not in MARKERS:
        return (f"This file is 0x{len(data):X} bytes. For the ME7, NoDiCE needs a complete 1 MB (0x100000) "
                "or 512 KB (0x80000) .bin that starts at address 0.")
    at = MARKERS[len(data)]
    if bytes(data[0x8000:0x8002]) not in STARTS or bytes(data[at:at + 2]) != MARKER:
        return ("This doesn't look like a complete ME7 file: the start of the program (0x8000) or the "
                f"\"software valid\" marker (0x{at:X}) is missing. The ECU wouldn't start with it.")
    return None


def flash_chunks(firmware_path, base_address=0, start=None):
    """[(address, data)] to write, or ValueError in plain English."""
    if start not in (None, ERASE_ALL):
        raise ValueError(f"The ME7 bootloader only erases at 0x{ERASE_ALL:X}, and that wipes everything it can "
                         f"write. A flash can't start at 0x{start:X}.")
    fw = load_firmware(firmware_path, base_address=base_address)
    if fw.source == "bin":
        if base_address:
            raise ValueError("For the ME7, the base address must be 0x0: the file has to be the whole flash.")
        with open(firmware_path, "rb") as fh:
            image = fh.read()
        if problem := image_problem(image):
            raise ValueError(problem)
        return [(lo, image[lo:hi]) for lo, hi in flash_regions(len(image))]
    for size in (FULL, SMALL):
        chunks = p1.cut_chunks(fw.chunks, flash_regions(size))
        if chunks is not None and max(a + len(d) for a, d in fw.chunks) <= size:
            image = bytearray(b"\xFF" * size)
            for a, d in chunks:
                image[a:a + len(d)] = d
            if problem := image_problem(image):
                raise ValueError(problem)
            return chunks
    raise ValueError("This .vbf doesn't cover 0x8000-0xDFFF and 0x10000 to the end of the flash. The bootloader "
                     "erases all of that first, so the file must fill all of it.")


def chunks_size(chunks):
    """The flash size these chunks are for."""
    return max(a + len(d) for a, d in chunks)


def chunks_family(chunks):
    return next((f for f in (family(d) for _, d in chunks) if f), None)


def speed_problem(chunks, baudrate):
    """The CAN speed is part of the software. The wrong kind would leave the car without its engine ECU."""
    fam = chunks_family(chunks)
    if fam and SPEEDS[fam] != baudrate:
        return (f"This file is {fam} software, which talks at {SPEEDS[fam] // 1000}k, but this car's network runs "
                f"at {baudrate // 1000}k. With this file the ECU couldn't talk to the rest of the car. "
                "Nothing was erased or written.")
    return None


# ---- talking to the loader ------------------------------------------------------------

def _read(can, ecu, lo, size):
    return bl.read_memory_fast(can, ecu, lo, size)


def look(can, ecu, on_status=None):
    """After the loader started: {"size", "family", "blank"}. Read-only.

    Raises when the loader gives only zeros, its way of saying it doesn't know
    the flash chip. "size" is None when the marker isn't there (an ECU whose
    last flash didn't finish).
    """
    start = _read(can, ecu, 0x8000, 8)
    if not any(start):
        raise RuntimeError("The bootloader gives only zeros for the flash, which is how it says that it doesn't "
                           "know this ECU's flash chip. Nothing was erased or written.")
    size = next((s for s, at in MARKERS.items() if _read(can, ecu, at, 2) == MARKER), None)
    blank = start == b"\xFF" * 8
    fam = None
    if size and not blank:
        fam = family(_read(can, ecu, FAMILY_AREA[0], FAMILY_AREA[1] - FAMILY_AREA[0]))
    if on_status:
        on_status(f"The ECU has {'512 KB' if size == SMALL else '1 MB' if size else 'an unknown amount'} of flash"
                  + (f" and {fam} software." if fam else "."))
    return {"size": size, "family": fam, "blank": blank}


def fit_problem(found, chunks):
    """Why this file must not go into the ECU that `look` found, or None."""
    size, fam = chunks_size(chunks), chunks_family(chunks)
    if found["size"] and found["size"] != size:
        return (f"This file is for an ECU with {size // 1024} KB of flash, and this ECU has {found['size'] // 1024} KB. "
                "Nothing was erased or written.")
    if found["family"] and fam and found["family"] != fam:
        return (f"This file is {fam} software and the ECU has {found['family']}. Those are different ECU hardware. "
                "Nothing was erased or written.")
    return None


REFUSED = ("Nothing was erased or written, so the ECU is as it was. The ME7 bootloader only erases at 0x8000, and "
           "only a flash chip it knows.")


def erase(can, ecu, on_status=None):
    bl.erase_me9(can, ecu, address=ERASE_ALL, on_status=on_status, refused=REFUSED)


def write(can, ecu, chunks, progress_cb=None, on_status=None, pause_point=None):
    """Write and verify. The last piece, with the marker, only goes out when
    everything before it was checked. So until the flash is right, the ECU
    waits in its bootloader and can be flashed again."""
    last, data = chunks[-1]
    pieces = [*chunks[:-1], (last, data[:-TAIL]), (last + len(data) - TAIL, data[-TAIL:])]
    try:
        for piece in pieces:
            bl.write_checked(can, ecu, piece, progress_cb, on_status, pause_point)
    except Exception as exc:
        raise RuntimeError(f"{str(exc).rstrip('.')}. The ECU's own bootloader isn't touched by a flash. "
                           + bl.FLASH_AGAIN) from exc
