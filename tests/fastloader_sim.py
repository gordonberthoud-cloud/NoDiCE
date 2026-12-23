"""A pretend P1 ME9.0 ECU for testing NoDiCE's fast loader on a PC.

`SimEcu` is a CanChannel. It starts as the ECU's primary bootloader (answers
C0, 9C, A8, B4, A0 like the real one, keeping what's uploaded), and when told
to jump to 0x7F81D0 it starts firmware/fastloader's pretend-ECU program,
which runs the REAL loader code (src/loader.c) against a simulated flash
chip. The uploaded bytes must be exactly NoDiCE's built loader image.
"""

import os
import select
import shutil
import subprocess
import tempfile
import time

from nodice.can.channel import CanChannel
from nodice.can.frame import CanFrame
from nodice.protocols.d2.bootloader import checksum8

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = os.path.join(ROOT, "firmware", "fastloader")
SIM = os.path.join(FW, "build", "fastloader-sim")


def build_sim():
    """Build the pretend ECU; returns its path, or None where it can't run.

    The pretend ECU uses POSIX pipes (poll, select on a pipe), so it runs on
    Linux/macOS only; the "Fast loader" workflow runs these tests on Linux.
    """
    if os.name != "posix" or not shutil.which("make") or not shutil.which("cc"):
        return None
    r = subprocess.run(["make", "-s", "sim"], cwd=FW, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("building the pretend ECU failed:\n" + r.stdout + r.stderr)
    return SIM


POWER_CUT = 5              # the pretend ECU's exit code with SIM_POWER_CUT


class PowerCut(Exception):
    pass


class SimEcu(CanChannel):
    def __init__(self, flash=None, env=None, drop_rx=None):
        self.tmp = tempfile.mkdtemp(prefix="nodice-sim-")
        self.flash_in = os.path.join(self.tmp, "in.bin")
        self.flash_out = os.path.join(self.tmp, "out.bin")
        with open(self.flash_in, "wb") as fh:
            fh.write(flash if flash is not None else b"\xFF" * 0x200000)
        self.env = dict(os.environ, SIM_FLASH=self.flash_in, SIM_FLASH_OUT=self.flash_out,
                        **(env or {}))
        self.proc = None
        self.ram = {}
        self.anchor = 0
        self.rx = []
        self.sent = []
        self.drop_rx = set(drop_rx or ())   # indexes of ECU->PC frames to lose
        self.rx_count = 0
        self.uploaded = None

    # ---- CanChannel ----------------------------------------------------

    def send(self, frame, timeout_ms=200):
        d = bytes(frame.data)
        self.sent.append(d)
        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    self.proc.stdin.write(d)
                    self.proc.stdin.flush()
                except BrokenPipeError:
                    pass
            return
        self._pbl(d)

    def receive(self, max_frames=16, timeout_ms=100):
        deadline = time.monotonic() + timeout_ms / 1000.0
        out = []
        while len(out) < max_frames:
            if self.rx:
                out.append(self.rx.pop(0))
                continue
            if self.proc is None:
                break
            left = deadline - time.monotonic()
            if left <= 0 and out:
                break
            r, _, _ = select.select([self.proc.stdout], [], [], max(0.0, left))
            if not r:
                break
            data = os.read(self.proc.stdout.fileno(), 8 * 256)
            if not data:
                if self.proc.wait(5) == POWER_CUT:
                    raise PowerCut("the pretend ECU lost its power")   # don't wait for answers
                break
            self._buf = getattr(self, "_buf", b"") + data
            while len(self._buf) >= 8:
                f, self._buf = self._buf[:8], self._buf[8:]
                i = self.rx_count
                self.rx_count += 1
                if i in self.drop_rx:
                    continue
                self.rx.append(CanFrame(0x00800021, f, extended=True))
            if out and not self.rx:
                break
        return out

    def clear_rx(self):
        # Only what has already arrived (like an adapter's buffer).
        self.rx = []

    # ---- primary bootloader -------------------------------------------

    def _reply(self, data):
        self.rx.append(CanFrame(0x00800021, bytes(data) + bytes(8 - len(data)), extended=True))

    def _pbl(self, d):
        if d[0] == 0xFF:
            return                                # sleep / wake broadcasts
        if d[0] != 0x7A:
            return
        cmd = d[1]
        if cmd == 0xC0:
            self._reply([0x7A, 0xC6])
        elif cmd == 0x9C:
            self.anchor = self.addr = int.from_bytes(d[2:6], "big")
            self._reply([0x7A, 0x9C])
        elif 0xA8 < cmd <= 0xAE:
            n = cmd - 0xA8
            for b in d[2:2 + n]:
                self.ram[self.addr] = b
                self.addr += 1
        elif cmd == 0xB4:
            end = int.from_bytes(d[2:6], "big")
            data = bytes(self.ram.get(a, 0) for a in range(self.anchor, end))
            self._reply([0x7A, 0xB1, checksum8(data)])
        elif cmd == 0xA0:
            lo = min(self.ram)
            self.uploaded = bytes(self.ram[a] for a in range(lo, max(self.ram) + 1))
            self.upload_at = lo
            if self.addr != 0x7F81D0:
                return
            self.proc = subprocess.Popen([SIM], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         env=self.env)

    # ---- after the run ---------------------------------------------------

    def flash(self, wait=5.0):
        """The flash contents the pretend ECU saved when it reset."""
        if self.proc is not None:
            try:
                self.proc.wait(wait)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                raise
        with open(self.flash_out, "rb") as fh:
            return fh.read()

    def close(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)


class FakeConn:
    """Stands in for operations.D2Connection with a SimEcu on HS."""
    device = None

    def __init__(self, ecu):
        self.can = ecu
        self.ms = None
        self.ms_error = None

    @property
    def buses(self):
        return [self.can]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False
