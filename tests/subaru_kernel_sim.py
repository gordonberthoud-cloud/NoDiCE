"""Drive the REAL Subaru kernel code (firmware/subaru_kernel/src/kernel.c)
against a simulated SH7058 on the PC.

`KernelSim` is a CanChannel the KernelClient talks through: frames go to the
pretend ECU's stdin (PC -> ECU) and come back from its stdout (ECU -> PC),
tagged with the diagnostic reply id 0x7E8. It runs the same kernel.c that the
real chip would run, so the read protocol is exercised end to end.
"""

import os
import select
import shutil
import subprocess
import tempfile
import time

from nodice.can.channel import CanChannel
from nodice.can.frame import CanFrame

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = os.path.join(ROOT, "firmware", "subaru_kernel")
SIM = os.path.join(FW, "build", "subaru-kernel-sim")
RESP_ID = 0x7E8


def build_sim():
    """Build the pretend ECU; returns its path, or None where it can't run."""
    if os.name != "posix" or not shutil.which("make") or not shutil.which("cc"):
        return None
    r = subprocess.run(["make", "-s", "sim"], cwd=FW, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("building the pretend Subaru ECU failed:\n" + r.stdout + r.stderr)
    return SIM


class KernelSim(CanChannel):
    def __init__(self, flash=None, eeprom=None, eeprom_size=512, eeprom_none=False):
        self.tmp = tempfile.mkdtemp(prefix="nodice-subk-")
        self.flash_in = os.path.join(self.tmp, "in.bin")
        with open(self.flash_in, "wb") as fh:
            fh.write(flash if flash is not None else b"\xFF" * 0x100000)
        env = dict(os.environ, SIM_FLASH=self.flash_in,
                   SIM_EEPROM_SIZE=str(eeprom_size))
        if eeprom_none:
            env["SIM_EEPROM_NONE"] = "1"
        if eeprom is not None:
            self.eeprom_in = os.path.join(self.tmp, "eep.bin")
            with open(self.eeprom_in, "wb") as fh:
                fh.write(bytes(eeprom).ljust(eeprom_size, b"\xFF")[:eeprom_size])
            env["SIM_EEPROM"] = self.eeprom_in
        self.proc = subprocess.Popen([SIM], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        self.rx = []
        self._buf = b""

    def send(self, frame, timeout_ms=200):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.write(bytes(frame.data).ljust(8, b"\x00")[:8])
                self.proc.stdin.flush()
            except BrokenPipeError:
                pass

    def receive(self, max_frames=16, timeout_ms=100):
        deadline = time.monotonic() + timeout_ms / 1000.0
        out = []
        while len(out) < max_frames:
            if self.rx:
                out.append(self.rx.pop(0))
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                break
            r, _, _ = select.select([self.proc.stdout], [], [], max(0.0, left))
            if not r:
                break
            data = os.read(self.proc.stdout.fileno(), 8 * 256)
            if not data:
                break
            self._buf += data
            while len(self._buf) >= 8:
                f, self._buf = self._buf[:8], self._buf[8:]
                self.rx.append(CanFrame(RESP_ID, f, extended=False))
        return out

    def clear_rx(self):
        self.rx = []

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)
