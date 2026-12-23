"""Build a flash job for the WiCAN Pro, which flashes a P1 ME9.0 on its own.

The WiCAN Pro (firmware 6.0.0-beta.17 or newer) can run a script from its
memory card and keep going when the phone or laptop is gone. So the PC does
all the thinking beforehand: this module turns a 2 MB image into one job file
that holds every CAN frame ready to send, and data/wican/p1_me9_flash.be (the
script) sends them, checks the ECU's answers and resends what got lost.

The ECU side is NoDiCE's own fast loader (see fastloader.py) or Volvo's, as
picked on the Flasher page.

Only put in a job when the user allowed it for this flash: the boot area
(0x000000-0x01FFFF) and the 0x090000 block. The script checks that again.
It works the same in the car and on the bench. The same script reads the ECU
to the memory card.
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
    boot           true when boot area writes are allowed
Offsets count from the first frame.

With Volvo's own loader (build_stock_job) there are no blocks and no
loader_version, but:
    stock          true
    erase          the address to erase at
    writes         [[addr, length, offset], ...] what has to be written, as plain data
    verify         [[lo, hi, checksum8], ...] every 64 KB that was erased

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
from .protocols.d2.bootloader import ME9_VERIFY_STEP, checksum8, nonblank_segments

MAGIC = b"NWJ1"
HEADER = 20
LOADER_VERSION = 1
PART = 0x20000            # the script has the same number
ECU_ADDR = 0x7A
WAKE_SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "wican", "nodice_wake.be")
LOG_SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "wican", "p1_me9_log.be")
CATCH_SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "wican", "p1_me9_catch.be")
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


def build_job(image, loader=None, allow_boot=False):
    """The job file (bytes) that makes an ECU's normal area equal `image`, with
    `allow_boot` the boot area too."""
    image = bytes(image)
    if len(image) != fl.FLASH_SIZE:
        raise ValueError(f"A WiCAN flash job needs a complete 2 MB (0x200000-byte) image, "
                         f"this one is 0x{len(image):X} bytes.")
    loader = fl.load_image() if loader is None else bytes(loader)
    frames = bytearray(_loader_frames(loader))
    blocks, total = [], 0
    for lo, hi in candidate_blocks(allow_boot):
        new = image[lo:hi]
        writes = []
        for addr, data in fl._pieces(lo, new, erased=True):
            writes.append([addr, len(data), len(frames)])
            frames += _write_frames(data)
            total += len(data)
        blocks.append([lo, hi, fl.crc32(new), writes])
    if not total:
        raise ValueError("That image is blank (all 0xFF) everywhere NoDiCE writes.")
    return _pack(loader, frames, blocks, total, **({"boot": True} if allow_boot else {}))


def _only_chunk(loader):
    if len(loader) != 1:
        raise ValueError("Over Wireless, NoDiCE only knows Volvo's own P1 ME9.0 bootloader.")
    return loader[0]


def build_stock_job(chunks, loader, erase_at):
    """The job file that flashes with Volvo's loader, the way the wired tool does.

    `chunks` is operations.flash_plan()'s [(address, data)], `loader` the
    loader's [(address, data)]; everything has been checked by then."""
    at, code = _only_chunk(loader)
    data = bytearray(_loader_frames(code))
    writes, verify = [], []
    for lo, new in chunks:
        for a, b in nonblank_segments(lo, new):
            writes.append([lo + a, b - a, len(data)])
            data += new[a:b] + bytes(-(b - a) % 4)
        for pos in range(0, len(new), ME9_VERIFY_STEP):
            piece = new[pos:pos + ME9_VERIFY_STEP]
            verify.append([lo + pos, lo + pos + len(piece), checksum8(piece)])
    if not writes:
        raise ValueError("That file is blank (all 0xFF) everywhere NoDiCE writes.")
    return _pack(code, data, [], sum(w[1] for w in writes),
                 at=at, stock=True, erase=erase_at, writes=writes, verify=verify)


def build_read_job(loader=None, stock=None):
    """The job file for reading: it only brings the loader, NoDiCE's own or
    Volvo's (`stock`, its [(address, data)])."""
    if stock:
        at, code = _only_chunk(stock)
        return _pack(code, _loader_frames(code), [], 0, at=at, stock=True, writes=[], verify=[])
    loader = fl.load_image() if loader is None else bytes(loader)
    return _pack(loader, _loader_frames(loader), [], 0)


def _pack(loader, frames, blocks, total, at=fl.LOADER_ADDRESS, **more):
    manifest = json.dumps({
        "v": 1,
        "loader": [at, at + len(loader), checksum8(loader),
                   (len(loader) + 5) // 6, 0],
        "loader_version": LOADER_VERSION,
        "blocks": blocks,
        "bytes": total,
        **more,
    }, separators=(",", ":")).encode("ascii")
    manifest += b" " * (-len(manifest) % 4)
    body = manifest + bytes(frames)
    return MAGIC + struct.pack(">IIII", len(manifest), HEADER + len(body), *word_sums(body)) + body


def job_parts(job):
    """The job cut up the way it lies on the card: <name>.0, <name>.1, ..."""
    return [job[i:i + PART] for i in range(0, len(job), PART)]
