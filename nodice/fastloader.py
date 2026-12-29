"""NoDiCE fast loader: the PC side.

NoDiCE's own loader for the P1 Bosch ME9.0 (firmware/fastloader/) runs in
the ECU's RAM in place of Volvo's secondary bootloader. It is uploaded and
started exactly like Volvo's (through the ECU's primary bootloader), then
talks the protocol below. Nothing is stored in the ECU: a power cycle or the
end-of-job wake-up (FF C8) restarts the ECU normally.

Frames (8 bytes, the usual bootloader CAN IDs):
    command / status  [0x7A, code, ...]
    data              [seq, 7 data bytes]   seq = frame index % 0x70

Data moves in blocks of up to 4 KB, each followed by a CRC-32 (zlib's), so a
damaged block is sent again on its own. Keep the codes in step with
firmware/fastloader/src/protocol.h.
"""

import os
import time
import zlib

from .can.frame import CanFrame
from .protocols.d2.framing import D2_CAN_ID

LOADER_ADDRESS = 0x7F81D0
IMAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "data", "fastloader", "p1_me9_fastloader.bin")

FL_ID = 0x7A
SEQ_MOD = 0x70
PER_FRAME = 7
BLOCK = 4096
UNIT = 256

C_HELLO, C_PEEK, C_IDENT, C_READ, C_READ_ACK, C_ABORT = 0x31, 0x32, 0x33, 0x34, 0x35, 0x36
C_EEPROM = 0x37
C_WRITE, C_WBLOCK_END, C_WBLOCK_RETRY, C_UNLOCK_BOOT = 0x38, 0x39, 0x3A, 0x3B
C_CRC, C_ERASE, C_RESET = 0x3C, 0x3E, 0x3F
R_ERROR = 0x7F


def R(code):
    return code + 0x40


E_OK, E_CRC, E_UNKNOWN = 0x00, 0x09, 0x0C
ERRORS = {
    0x02: "that address or length is outside what the loader allows",
    0x03: "that's the boot area (or the 0x90000 block): it needs 'Allow boot area writes'",
    0x04: "the flash chip isn't the ST M58BW016 the loader knows how to write",
    0x05: "the flash chip reported an erase failure",
    0x06: "the flash chip reported a program failure",
    0x07: "what was written doesn't read back the same",
    0x08: "that spot needs erasing first (it can't turn 0 bits back into 1)",
    0x09: "the data arrived damaged",
    0x0A: "the flash chip never finished",
    0x0B: "the loader wasn't expecting that command right now",
    0x0C: "the loader doesn't know that command",
    0x0D: "the address isn't on a flash block / 256-byte boundary",
    0x0E: "the serial bus the EEPROM chip is on never finished",
}

# The EEPROM is a separate serial chip with no address of its own in the CPU's
# memory: the loader reads the chip for READs that start here. Read only.
EE_BASE = 0xEE000000
EE_SIZE = 0x400

# Flash layout (ST M58BW016, bottom boot): 8 x 8 KB, then 31 x 64 KB.
FLASH_SIZE = 0x200000
PBL_TABLE = 0x7F8080
PROTECTED = ((0x000000, 0x020000), (0x090000, 0x0A0000))


def flash_blocks():
    """[(start, end)] of every erase block, low to high."""
    blocks = [(a, a + 0x2000) for a in range(0, 0x10000, 0x2000)]
    blocks += [(a, a + 0x10000) for a in range(0x10000, FLASH_SIZE, 0x10000)]
    return blocks


def block_of(addr):
    for lo, hi in flash_blocks():
        if lo <= addr < hi:
            return lo, hi
    raise ValueError(f"0x{addr:X} is outside the 2 MB flash")


def is_protected(lo, hi):
    return any(lo < p_hi and hi > p_lo for p_lo, p_hi in PROTECTED)


def load_image():
    with open(IMAGE_PATH, "rb") as fh:
        return fh.read()


class FastLoaderError(RuntimeError):
    code = None         # the loader's error code, when it answered with one


class TooFast(FastLoaderError):
    """The adapter loses frames even in the smallest pieces."""


def _u32(v):
    return [(v >> 24) & 0xFF, (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF]


def _be32(b):
    return (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]


def _units(length):
    if length % UNIT or length <= 0 or length // UNIT > 0xFFFF:
        raise ValueError(f"length 0x{length:X} must be a whole number of 256-byte units")
    n = length // UNIT
    return [(n >> 8) & 0xFF, n & 0xFF]


def crc32(data):
    return zlib.crc32(bytes(data)) & 0xFFFFFFFF


class FastLoader:
    """Talk to NoDiCE's loader once it's running (see start())."""

    def __init__(self, channel, on_status=None, timeout_ms=3000):
        self.can = channel
        self.on_status = on_status or (lambda m: None)
        self.timeout_ms = timeout_ms
        self.resends = 0
        self.small_pieces = False        # True: an adapter that may not keep up, see _read_small()
        self.block_timeout_ms = 8000     # programming 4 KB takes well under a second

    # ---- low level ----------------------------------------------------

    def _frame(self, data):
        payload = bytes(data) + bytes(8 - len(data))
        return CanFrame(D2_CAN_ID, payload[:8], extended=True)

    def _cmd(self, code, args=()):
        self.can.send(self._frame([FL_ID, code] + list(args)), 1000)

    def _next(self, timeout_ms):
        """Next frame addressed like ours, or None on timeout."""
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            left = int((deadline - time.monotonic()) * 1000)
            if left <= 0:
                return None
            f = self.can.receive_one(left)
            if f is None:
                return None
            if len(f.data) == 8:
                return bytes(f.data)

    def _wait(self, cmd, codes, timeout_ms=None, quiet_ms=None):
        """Wait for a status frame with one of `codes`; raise on R_ERROR."""
        timeout_ms = timeout_ms or self.timeout_ms
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            d = self._next(min(quiet_ms or timeout_ms, int((deadline - time.monotonic()) * 1000) + 1))
            if d is None:
                if quiet_ms:
                    break
                continue
            if d[0] != FL_ID:
                continue
            if d[1] == R_ERROR and d[2] == cmd:
                exc = FastLoaderError(self._error_text(cmd, d[3], _be32(d[4:8])))
                exc.code = d[3]
                raise exc
            if d[1] in codes:
                return d
        raise FastLoaderError(f"No answer from the NoDiCE loader (command 0x{cmd:02X})")

    @staticmethod
    def _error_text(cmd, code, detail):
        what = ERRORS.get(code, f"error 0x{code:02X}")
        return f"NoDiCE loader refused (command 0x{cmd:02X}): {what} [0x{detail:X}]"

    # ---- commands -----------------------------------------------------

    def hello(self, timeout_ms=1000):
        self.can.clear_rx()
        self._cmd(C_HELLO)
        d = self._wait(C_HELLO, [R(C_HELLO)], timeout_ms)
        return {"version": d[2], "flash_type": d[3], "rx_buffers": d[4],
                "ticks": (d[5] << 16) | (d[6] << 8) | d[7]}

    def peek(self, addr):
        self._cmd(C_PEEK, _u32(addr))
        return _be32(self._wait(C_PEEK, [R(C_PEEK)])[2:6])

    def ident(self):
        self._cmd(C_IDENT)
        d = self._wait(C_IDENT, [R(C_IDENT)])
        return {"manufacturer": d[3], "device": (d[4] << 8) | d[5], "flash_type": d[6]}

    def eeprom_info(self):
        """CPU ID, chip select used and the EEPROM chip's status byte."""
        self._cmd(C_EEPROM)
        d = self._wait(C_EEPROM, [R(C_EEPROM)])
        return {"cpu_id": _be32(d[2:6]), "select": d[6], "status": d[7]}

    def crc(self, addr, length):
        self._cmd(C_CRC, _u32(addr) + _units(length))
        return _be32(self._wait(C_CRC, [R(C_CRC)], timeout_ms=30000)[2:6])

    def unlock_boot(self):
        self._cmd(C_UNLOCK_BOOT, list(b"BOOT"))
        self._wait(C_UNLOCK_BOOT, [R(C_UNLOCK_BOOT)])

    def reset(self):
        self._cmd(C_RESET, list(b"RST"))

    def erase(self, addr, quiet_ms=10000, timeout_ms=60000):
        """Erase the flash block at addr. Returns False if it was blank already."""
        self.can.clear_rx()
        self._cmd(C_ERASE, _u32(addr))
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            d = self._wait(C_ERASE, [R(C_ERASE)], timeout_ms=quiet_ms, quiet_ms=quiet_ms)
            if d[2] == 0x00:
                return True
            if d[2] == 0x03:
                return False
        raise FastLoaderError(f"Erasing 0x{addr:X} took too long")

    # ---- read ---------------------------------------------------------

    def read(self, addr, length, progress_cb=None, should_stop=None, block_tries=6):
        """Read [addr, addr+length). length: whole 256-byte units."""
        progress_cb = progress_cb or (lambda n: None)
        should_stop = should_stop or (lambda: False)
        if self.small_pieces:
            return self._read_small(addr, length, progress_cb, should_stop)
        return self._read_run(addr, length, progress_cb, should_stop, block_tries)

    def _read_run(self, addr, length, progress_cb, should_stop, block_tries):
        out = bytearray()
        self.can.clear_rx()
        self._cmd(C_READ, _u32(addr) + _units(length))
        block = 0
        while len(out) < length:
            n = min(BLOCK, length - len(out))
            for attempt in range(block_tries):
                data, why = self._read_block(block, n)
                if data is not None:
                    break
                self.resends += 1
                if block_tries == 1:
                    continue                         # _read_small() asks for less
                self.on_status(f"Block at 0x{addr + len(out):X} came in damaged ({why}); asking again")
                self.can.clear_rx()
                self._cmd(C_READ_ACK, [(block >> 8) & 0xFF, block & 0xFF, 0])
            else:
                self._abort()
                raise FastLoaderError(f"Reading 0x{addr + len(out):X} kept failing")
            out += data
            progress_cb(n)
            stop = should_stop()
            if stop and len(out) < length:
                self._abort()
                return bytes(out)
            self._cmd(C_READ_ACK, [(block >> 8) & 0xFF, block & 0xFF, 1])
            block = (block + 1) & 0xFFFF
        return bytes(out)

    SMALL_TRIES = 6

    def _read_small(self, addr, length, progress_cb, should_stop):
        """The same for an adapter with little memory of its own: the loader
        sends a block as fast as the bus goes, so ask for no more at a time than
        gets through. Starts with 256 bytes and finds out."""
        out, size, most, good, failed = bytearray(), UNIT, BLOCK, 0, 0
        while len(out) < length and not should_stop():
            n = min(size, length - len(out))
            try:
                out += self._read_run(addr + len(out), n, lambda _n: None, lambda: False, 1)
            except FastLoaderError as exc:
                if exc.code is not None:
                    raise                            # the loader refused: asking for less won't help
                good, failed = 0, failed + 1
                if n > UNIT:
                    most = size = max(UNIT, n // 2 // UNIT * UNIT)
                elif failed >= self.SMALL_TRIES:
                    raise TooFast("This adapter can't keep up with the ECU: even 256 bytes at a time don't come "
                                  "through whole. Nothing was changed on the ECU. Use another adapter to read.") from exc
                continue
            progress_cb(n)
            good, failed = good + 1, 0
            if good >= 4 and size < most:
                size, good = min(size * 2, most), 0
        return bytes(out)

    def _abort(self):
        try:
            self._cmd(C_ABORT)
            self._wait(C_ABORT, [R(C_ABORT)], timeout_ms=1000)
        except FastLoaderError:
            pass
        self.can.clear_rx()

    def _read_block(self, block, n, quiet_ms=1500):
        count = (n + PER_FRAME - 1) // PER_FRAME
        frames = []
        while True:
            d = self._next(quiet_ms)
            if d is None:
                return None, f"stopped after {len(frames)} of {count} frames"
            if d[0] == FL_ID:
                if d[1] == R_ERROR:
                    raise FastLoaderError(self._error_text(C_READ, d[3], _be32(d[4:8])))
                if d[1] != R(C_READ):
                    continue
                if ((d[2] << 8) | d[3]) != block:
                    continue                     # an old block's trailer
                break
            frames.append(d)
        if len(frames) != count:
            return None, f"{len(frames)} of {count} frames"
        data = bytearray()
        for i, f in enumerate(frames):
            if f[0] != i % SEQ_MOD:
                return None, f"frame {i} out of order"
            data += f[1:8]
        data = bytes(data[:n])
        if crc32(data) != _be32(d[4:8]):
            return None, "CRC mismatch"
        return data, None

    # ---- write --------------------------------------------------------

    def write(self, addr, data, progress_cb=None, pause_point=None, block_tries=6):
        """Program data at addr (256-byte aligned, whole 256-byte units).

        The area must already read 0xFF where bits need to become 1 (the
        loader refuses otherwise); it verifies every block it writes.
        """
        progress_cb = progress_cb or (lambda n: None)
        data = bytes(data)
        self.can.clear_rx()
        self._cmd(C_WRITE, _u32(addr) + _units(len(data)))
        self._wait(C_WRITE, [R(C_WRITE)])
        block, pos = 0, 0
        while pos < len(data):
            chunk = data[pos:pos + BLOCK]
            frames = []
            for i in range(0, len(chunk), PER_FRAME):
                piece = chunk[i:i + PER_FRAME]
                frames.append(self._frame([(i // PER_FRAME) % SEQ_MOD] + list(piece)
                                          + [0] * (PER_FRAME - len(piece))))
            trailer = self._frame([FL_ID, C_WBLOCK_END] + _u32(crc32(chunk)))
            for attempt in range(block_tries):
                self.can.send_many(frames, 5000)
                self.can.send(trailer, 1000)
                status = self._wblock_status(block)
                if status is None and pos + len(chunk) == len(data) \
                        and self.crc(addr + pos, len(chunk)) == crc32(chunk):
                    status = E_OK        # only the last answer got lost
                if status == E_OK:
                    break
                if status is None:
                    raise FastLoaderError(f"The loader stopped while writing 0x{addr + pos:X}")
                self.resends += 1
                self.on_status(f"Block at 0x{addr + pos:X} arrived damaged; sending it again")
            else:
                raise FastLoaderError(f"Writing 0x{addr + pos:X} kept failing")
            pos += len(chunk)
            progress_cb(len(chunk))
            block = (block + 1) & 0xFFFF
            if pause_point is not None and pos < len(data):
                pause_point()          # the loader just waits for the next block

    def _wblock_status(self, block, timeout_ms=None):
        """The loader's verdict on `block`; None when it has stopped writing
        (it does after the last block) and no verdict came through."""
        timeout_ms = timeout_ms or self.block_timeout_ms
        try:
            d = self._wait(C_WRITE, [R(C_WBLOCK_END)], timeout_ms=timeout_ms)
        except FastLoaderError as exc:
            if "No answer" not in str(exc):
                raise
            # Our trailer or the loader's answer got lost. Asking the loader to
            # forget the block shows which one it is waiting for.
            self._cmd(C_WBLOCK_RETRY)
            try:
                d = self._wait(C_WBLOCK_RETRY, [R(C_WBLOCK_END)], timeout_ms=timeout_ms)
            except FastLoaderError as refused:
                if refused.code == E_UNKNOWN:
                    return None
                raise
            if ((d[2] << 8) | d[3]) == (block + 1) & 0xFFFF:
                return E_OK              # it has this one already
        if ((d[2] << 8) | d[3]) != block and d[4] == E_OK:
            raise FastLoaderError("The loader answered for the wrong block")
        return d[4]


# ---------------------------------------------------------------------------
# Starting it
# ---------------------------------------------------------------------------

def start(can, ecu_addr, on_status=None, image=None):
    """Upload NoDiCE's loader through the primary bootloader and start it.

    The PBL must already be running (start_pbl). Returns a FastLoader.
    """
    from .protocols import d2
    on_status = on_status or (lambda m: None)
    image = image if image is not None else load_image()
    d2.bootloader.transfer_data(can, ecu_addr, [(LOADER_ADDRESS, image)], None, on_status)
    on_status(f"Starting NoDiCE's loader at 0x{LOADER_ADDRESS:X}...")
    d2.bootloader.start_routine(can, ecu_addr, LOADER_ADDRESS, on_status)
    fl = FastLoader(can, on_status)
    for _ in range(3):
        try:
            info = fl.hello()
            break
        except FastLoaderError:
            continue
    else:
        raise FastLoaderError(
            "The ECU took NoDiCE's loader but it isn't answering. The ECU may only run "
            "Volvo's own loader. Turn the ignition off for 30 seconds and back on, then "
            "use the Volvo bootloader.")
    fl.info = info
    on_status(f"NoDiCE loader v{info['version']} running ({info['rx_buffers']} receive buffers).")
    return fl


# ---------------------------------------------------------------------------
# EEPROM contents
# ---------------------------------------------------------------------------

def eeprom_valid_blocks(data):
    """How many of the 32-byte EEPROM blocks carry a right checksum: 30 data
    bytes plus the 16-bit checksum add up to 0xFFFF less a small number that
    goes with the block. (Worked out from one real 1 KB EEPROM, 2026-12-29.)
    All-zero blocks are unused and don't count."""
    n = 0
    for at in range(0, len(data) - 31, 32):
        b = data[at:at + 32]
        n += any(b) and (sum(b[:30]) + (b[30] << 8) + b[31]) & 0xFFFF >= 0xFFE0
    return n


# ---------------------------------------------------------------------------
# Planning a smart flash (pure: no car needed)
# ---------------------------------------------------------------------------

class FlashStep:
    """What to do with one flash block."""

    def __init__(self, lo, hi, action, writes, reason=""):
        self.lo, self.hi = lo, hi
        self.action = action          # "skip" | "program" | "erase"
        self.writes = writes          # [(addr, bytes)] 256-byte aligned pieces
        self.reason = reason

    @property
    def bytes(self):
        return sum(len(d) for _, d in self.writes)

    def __repr__(self):
        return f"FlashStep(0x{self.lo:X}, {self.action}, {self.bytes} bytes)"


def _pieces(lo, new, old=None, erased=False):
    """256-byte pieces of `new` (block starting at lo) that must be written.

    After an erase: every piece that isn't all 0xFF. Without an erase: every
    piece that differs from `old`.
    """
    out = []
    for off in range(0, len(new), UNIT):
        piece = new[off:off + UNIT]
        if erased:
            if piece != b"\xFF" * len(piece):
                out.append((lo + off, piece))
        elif old is not None and piece != old[off:off + UNIT]:
            out.append((lo + off, piece))
    merged = []
    for a, d in out:
        if merged and merged[-1][0] + len(merged[-1][1]) == a and len(merged[-1][1]) < 0x10000:
            merged[-1] = (merged[-1][0], merged[-1][1] + d)
        else:
            merged.append((a, d))
    return merged


def plan_block(lo, hi, new, ecu_crc, old=None):
    """Decide one block. `old` = what the ECU holds (read back), if known."""
    if crc32(new) == ecu_crc:
        return FlashStep(lo, hi, "skip", [], "already the same")
    if old is not None and all((o & n) == n for o, n in zip(old, new)):
        return FlashStep(lo, hi, "program", _pieces(lo, new, old=old),
                         "only clears bits: no erase needed")
    return FlashStep(lo, hi, "erase", _pieces(lo, new, erased=True), "changed")


def finalize_plan(steps, image, marker1, marker2):
    """Make the 'software valid' markers safe.

    The ECU starts its software only when both markers (and the first word of
    the program) are right. The loader clears marker 1 before it changes
    anything, and marker 2 when the 0x1E0000 block is erased. So whenever
    anything is written, erase or not, marker 1's block is rewritten from the
    file as the very LAST step: until its final word is in, a flash that's cut
    short leaves the ECU waiting in its bootloader. Marker 2's block, if it's
    needed, goes just before it. (An ECU with a marker elsewhere: 0x1E0000
    always goes before the other marker block, because erasing it clears
    marker 2.) `image` is the 2 MB file.
    """
    if not any(s.action != "skip" for s in steps):
        return steps
    markers = [marker1]
    if (any(s.action == "erase" and s.lo == 0x1E0000 for s in steps)
            or (marker1 is not None and 0x1E0000 <= marker1 < 0x1F0000)):   # erased for marker 1
        markers.append(marker2)
    last = []
    for m in reversed(markers):
        if m is None or not (0 <= m < FLASH_SIZE):
            continue
        lo, hi = block_of(m)
        last = [s for s in last if s.lo != lo]       # both in one block: once, at the end
        new = bytes(image[lo:hi])
        last.append(FlashStep(lo, hi, "erase", _pieces(lo, new, erased=True),
                              "holds the 'software valid' marker: written last"))
    last.sort(key=lambda s: s.lo != 0x1E0000)
    taken = {s.lo for s in last}
    return [s for s in steps if s.lo not in taken] + last
