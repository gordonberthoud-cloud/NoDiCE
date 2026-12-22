"""Build a flash job for the WiCAN Pro, which flashes a P1 ME9.0 on its own.

The WiCAN Pro (firmware 6.0.0-beta.17 or newer) can run a script from its
memory card and keep going when the phone or laptop is gone. So the PC does
all the thinking beforehand: this module turns a 2 MB image into one job file
that holds every CAN frame ready to send, and data/wican/p1_me9_flash.be (the
script) sends them, checks the ECU's answers and resends what got lost.

The ECU side is NoDiCE's own fast loader (see fastloader.py); its 4 KB blocks
with a CRC and an answer each are what makes this workable.

Never put in a job: the boot area (0x000000-0x01FFFF) and the 0x090000 block.
Before a flash the script stops when it finds itself in a car, unless it was
started for one. The same script reads the ECU to the memory card.
wican_link.py sends the job and follows the run.

Job file (big-endian):
    0   "NWJ1"
    4   length of the manifest, spaces included (a multiple of 4)
    8   size of the whole file
    12  sum A, sum B of everything from byte 20 on (see word_sums)
    20  manifest (JSON), then the frames, 8 bytes each

Manifest:
    v              1
    loader         [address, end, checksum8, frames, offset]
    loader_version what HELLO must answer
    blocks         [[lo, hi, crc32, [[addr, length, offset], ...]], ...]
                   every flash block the job covers, low to high; the writes
                   are its non-blank parts. The frames of a write come in
                   4 KB pieces: data frames, then the piece's CRC frame.
    bytes          data bytes if every block had to be written
Offsets count from the first frame.

The WiCAN takes files of 2 MB at most and a full job can be a little more, so
the job goes onto the card in parts (see job_parts). Small parts also mean
that a connection that drops only costs the part it was sending.
"""

import json
import os
import struct
import sys
import array

from . import fastloader as fl
from .fast_ops import candidate_blocks
from .protocols.d2.bootloader import checksum8

MAGIC = b"NWJ1"
HEADER = 20
LOADER_VERSION = 1
PART = 0x20000            # the script has the same number
ECU_ADDR = 0x7A
WAKE_SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "wican", "nodice_wake.be")
LOG_SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "wican", "p1_me9_log.be")
SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "data", "wican", "p1_me9_flash.be")


def word_sums(data):
    """Two running sums over big-endian 32-bit words, as the script does them."""
    words = array.array("I", data)
    if words.itemsize != 4 or len(data) % 4:
        raise ValueError("word_sums needs whole 32-bit words")
    if sys.byteorder == "little":
        words.byteswap()
    a = b = 0
    for w in words:
        a += w
        b += a
    return a & 0xFFFFFFFF, b & 0xFFFFFFFF


def _loader_frames(image):
    out = bytearray()
    for i in range(0, len(image), 6):
        piece = image[i:i + 6]
        out += bytes([ECU_ADDR, 0xA8 + len(piece)]) + piece + bytes(6 - len(piece))
    return bytes(out)


def _write_frames(data):
    """The frames that carry one write: 4 KB pieces, each with its CRC frame."""
    out = bytearray()
    for pos in range(0, len(data), fl.BLOCK):
        piece = data[pos:pos + fl.BLOCK]
        for n, i in enumerate(range(0, len(piece), fl.PER_FRAME)):
            part = piece[i:i + fl.PER_FRAME]
            out += bytes([n % fl.SEQ_MOD]) + part + bytes(fl.PER_FRAME - len(part))
        out += struct.pack(">BBIH", fl.FL_ID, fl.C_WBLOCK_END, fl.crc32(piece), 0)
    return bytes(out)


def build_job(image, loader=None):
    """The job file (bytes) that makes an ECU's normal area equal `image`."""
    image = bytes(image)
    if len(image) != fl.FLASH_SIZE:
        raise ValueError(f"A WiCAN flash job needs a complete 2 MB (0x200000-byte) image, "
                         f"this one is 0x{len(image):X} bytes.")
    loader = fl.load_image() if loader is None else bytes(loader)
    frames = bytearray(_loader_frames(loader))
    blocks, total = [], 0
    for lo, hi in candidate_blocks(allow_boot=False):
        new = image[lo:hi]
        writes = []
        for addr, data in fl._pieces(lo, new, erased=True):
            writes.append([addr, len(data), len(frames)])
            frames += _write_frames(data)
            total += len(data)
        blocks.append([lo, hi, fl.crc32(new), writes])
    if not total:
        raise ValueError("That image is blank (all 0xFF) everywhere NoDiCE writes.")
    return _pack(loader, frames, blocks, total)


def build_read_job(loader=None):
    """The job file for reading: it only brings the loader."""
    loader = fl.load_image() if loader is None else bytes(loader)
    return _pack(loader, _loader_frames(loader), [], 0)


def _pack(loader, frames, blocks, total):
    manifest = json.dumps({
        "v": 1,
        "loader": [fl.LOADER_ADDRESS, fl.LOADER_ADDRESS + len(loader), checksum8(loader),
                   (len(loader) + 5) // 6, 0],
        "loader_version": LOADER_VERSION,
        "blocks": blocks,
        "bytes": total,
    }, separators=(",", ":")).encode("ascii")
    manifest += b" " * (-len(manifest) % 4)
    body = manifest + bytes(frames)
    return MAGIC + struct.pack(">IIII", len(manifest), HEADER + len(body), *word_sums(body)) + body


def job_parts(job):
    """The job cut up the way it lies on the card: <name>.0, <name>.1, ..."""
    return [job[i:i + PART] for i in range(0, len(job), PART)]
