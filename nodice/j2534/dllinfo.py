"""Work out whether a Windows .dll/.exe is 32-bit or 64-bit.

A 64-bit program cannot load a 32-bit driver .dll (and vice versa) -- Windows
just refuses with "not a valid Win32 application". Most J2534 adapter drivers,
including the MongoosePro ones, ship 32-bit only. Reading the bitness straight
from the file's PE header lets us explain that plainly up front instead of
failing with a cryptic error. Pure Python, so it also runs (and is tested) off
Windows.
"""

import struct

# IMAGE_FILE_HEADER.Machine values we care about.
_MACHINE_BITS = {
    0x014C: 32,   # IMAGE_FILE_MACHINE_I386
    0x01C4: 32,   # IMAGE_FILE_MACHINE_ARMNT
    0x8664: 64,   # IMAGE_FILE_MACHINE_AMD64
    0xAA64: 64,   # IMAGE_FILE_MACHINE_ARM64
}


def dll_bits(path):
    """Return 32 or 64 for a Windows PE file, or None if it can't be read."""
    try:
        with open(path, "rb") as fh:
            if fh.read(2) != b"MZ":
                return None
            fh.seek(0x3C)
            (pe_offset,) = struct.unpack("<I", fh.read(4))
            fh.seek(pe_offset)
            if fh.read(4) != b"PE\0\0":
                return None
            (machine,) = struct.unpack("<H", fh.read(2))
    except (OSError, struct.error):
        return None
    return _MACHINE_BITS.get(machine)


def process_bits():
    """32 or 64 -- the bitness of the Python process we're running in."""
    return struct.calcsize("P") * 8
