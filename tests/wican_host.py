"""A pretend WiCAN Pro: runs the real flash script against the pretend ECU.

The script runs in the real script language (Berry, the version the WiCAN
firmware uses, see firmware/wican). Every WiCAN function it calls arrives
here and behaves as MeatPi documents it: a send drops what was received
before it, only flash_* may be used after flash_commit(), Stop is a kill
before the commit and a request after it, and a run that doesn't end well
leaves the lock on. Written from MeatPi's documentation; none of their code
is used. Not tested against a real WiCAN Pro.

The script's clock is this class's own: waiting for something that never
comes costs no real time beyond a short look.
"""

import json
import os
import subprocess
import time

from nodice import wican
from nodice.can.frame import CanFrame
from nodice.formats import load_firmware
from nodice.platforms import p1
from nodice.protocols.d2.bootloader import checksum8
from tests.fastloader_sim import SimEcu

STOCK = load_firmware(p1.ME9_SBL_PATH)      # Volvo's loader
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = os.path.join(ROOT, "firmware", "wican")
HOST = os.path.join(FW, "build", "berry_host")
PRELUDE = os.path.join(FW, "prelude.be")

ANSWER_WAIT_S = 0.6       # the pretend ECU answers far sooner than this


def build_host():
    """The script runner's path, or None where Berry hasn't been fetched.

    `make -C firmware/wican` fetches it once. NODICE_REQUIRE_BERRY=1 (set in
    the workflow) turns a missing one into an error, so the tests can't be
    skipped there without anyone noticing.
    """
    have = os.path.exists(os.path.join(FW, "build", "berry", "src", "berry.h"))
    need = os.environ.get("NODICE_REQUIRE_BERRY") == "1"
    if os.name != "posix" or not (have or need):
        return None
    r = subprocess.run(["make", "-s"], cwd=FW, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("building the script runner failed:\n" + r.stdout + r.stderr)
    return HOST


class Unplugged(Exception):
    """The WiCAN lost power (raised by a test's hook)."""


class Raise(Exception):
    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


class Car:
    """Puts a pretend ECU in a car: the other modules chatter on its bus until
    they're told to sleep, and the central module says who it is when asked.
    In a real car the dash is dark while `asleep`. `body` is its other bus
    (pins 3 and 11), with nothing on it but sleep and wake."""

    def __init__(self, ecu, vin_reply="8F50F9FB59563100", lose=0):
        self.asleep, self.sleeps, self.wakes, self.asked = False, 0, 0, 0
        self.body_asleep, self.body_sleeps, self.body_wakes = False, 0, 0
        self.body_alone = False             # was the body bus ever the only one asleep?
        ecu.car = self
        real = ecu.send

        def add(can_id, data):
            ecu.rx.append(CanFrame(can_id, bytes.fromhex(data), extended=True))

        def send(frame, *a, **k):
            data = bytes(frame.data)
            if data[:2] == b"\xFF\x86":
                self.asleep, self.sleeps = True, self.sleeps + 1
            elif data[:2] == b"\xFF\xC8":
                self.asleep, self.wakes = False, self.wakes + 1
            elif not self.asleep:
                add(0x01234567, "0000000000000000")
                add(0x0110483C, "7A00000000000000")      # starts like the ECU's own answers
                if data[:4] == b"\xCB\x50\xB9\xFB":
                    self.asked += 1
                    if self.asked > lose:
                        add(0x00800003, vin_reply)
            self.body_alone |= self.body_asleep and not self.asleep
            return real(frame, *a, **k)
        ecu.send = send

    def body(self, data):
        if data[:2] == b"\xFF\x86":
            self.body_asleep, self.body_sleeps = True, self.body_sleeps + 1
        elif data[:2] == b"\xFF\xC8":
            self.body_asleep, self.body_wakes = False, self.body_wakes + 1
        self.body_alone |= self.body_asleep and not self.asleep


class StockEcu(SimEcu):
    """The same pretend ECU, but it also takes Volvo's loader and then behaves as
    that one's code says: it erases at
    two addresses only, says A9 01 when just two more frames fit in its buffer,
    and never admits that something went wrong."""

    BUSY_EVERY = 500

    def __init__(self, flash):
        super().__init__(flash)
        self.mem, self.sbl, self.resets = bytearray(flash), False, 0
        self.erased, self.ptr, self.busy, self.overrun = None, None, None, False
        self.writes, self.bad_byte = 0, None

    def send(self, frame, timeout_ms=200):
        super().send(frame, timeout_ms)
        if self.proc is not None and bytes(frame.data[:2]) == b"\xFF\xC8":
            self.proc.wait(5)               # NoDiCE's loader restarts the ECU
            self.mem = bytearray(super().flash())
            self.proc, self.ram, self.rx, self._buf = None, {}, [], b""
            self.resets += 1

    def _pbl(self, d):
        if d[:2] == b"\xFF\xC8":
            self.sbl, self.erased, self.ram = False, None, {}
            self.resets += 1
        elif self.sbl:
            self._stock(d)
        else:
            if d[:2] == b"\x7A\xA0" and self._image() == STOCK.chunks[0][1]:
                self.sbl = True
                return self._reply(b"\x7A\xA0")
            if d[:2] == b"\x7A\xA0":
                with open(self.flash_in, "wb") as fh:
                    fh.write(self.mem)
            super()._pbl(d)

    def _image(self):
        lo = min(self.ram)
        return bytes(self.ram[a] for a in range(lo, max(self.ram) + 1))

    def _stock(self, d):
        if d[0] != 0x7A:
            return
        cmd, arg = d[1], int.from_bytes(d[2:6], "big")
        if cmd == 0xC0:
            self.sbl, self.ram = False, {}
            self._reply(b"\x7A\xC6")
        elif cmd == 0x9C:
            if p1.me9_sbl_range_problem(arg, 1) is None:
                self.anchor = self.ptr = arg
                self._reply(d)
        elif cmd == 0xF8:
            if self.anchor not in p1.ME9_ERASE_TARGETS:
                return self._reply(b"\x7A\xF9\x02")
            self.erased = p1.ME9_ERASE_TARGETS[self.anchor]
            for lo, hi in self.erased:
                self.mem[lo:hi] = b"\xFF" * (hi - lo)
                self._reply(b"\x7A\xF9\x01")
            self._reply(b"\x7A\xF9\x00")
        elif 0xA8 < cmd <= 0xAE:
            if self.erased is None:
                return self._reply(b"\x7A\xA9\x02")
            if self.busy is not None:
                self.busy += 1
                self.overrun |= self.busy > 2
            for b in d[2:2 + cmd - 0xA8]:
                self.mem[self.ptr] &= b if self.ptr != self.bad_byte else 0
                self.ptr += 1
            self.writes += 1
            if self.writes % self.BUSY_EVERY == 0:
                self.busy = 0
                self._reply(b"\x7A\xA9\x01")
        elif cmd == 0xB4:
            self._reply(bytes([0x7A, 0xB1, checksum8(self.mem[self.anchor:arg])]))

    def receive(self, max_frames=16, timeout_ms=100):
        got = super().receive(max_frames, timeout_ms)
        if not got and self.busy is not None and timeout_ms:
            self.busy = None                # it has caught up
            self._reply(b"\x7A\xA9\x00")
            got = super().receive(max_frames, timeout_ms)
        return got

    def flash(self, wait=5.0):
        return bytes(self.mem) if self.proc is None else super().flash(wait)


class PretendWican:
    def __init__(self, ecu, job):
        self.ecu = ecu
        self.sd = {}
        self.put_job(job)
        self.lock = "idle"
        self.on_send = lambda data: None    # may raise Unplugged / Raise, or return "lose"
        self.on_reply = lambda data: None   # may return "lose"
        self.sent = []
        self.body_deaf = 0                  # this many sends on the body bus fail
        self.may_unlock = False             # True: a flash the user allowed to write the boot area
        self.real_time = False              # True: sleeping takes as long as it says

    def put_job(self, job):
        self.sd = {f"/sd/job.{i}": p for i, p in enumerate(wican.job_parts(bytes(job)) or [b""])}

    def tick(self, script=wican.WAKE_SCRIPT_PATH):
        """The WiCAN's rule runs a script by itself. Returns False if it can't."""
        if self.lock != "idle":
            return False
        kept = self.log, self.phases, self.progress, self.states, self.abort, self.error
        ok = self.run(script)
        self.log, self.phases, self.progress, self.states, self.abort, self.error = kept
        return ok

    def run(self, script=wican.SCRIPT_PATH, **params):
        """One async run. Returns True when the script ended without an error."""
        self.params = dict({"job": "/sd/job"}, **params)
        self.committed = self.abort = self.killed = False
        self.log, self.phases, self.progress, self.states = [], [], (0, 0), []
        self.clock_us = 0.0
        self.t0 = time.monotonic()
        p = subprocess.Popen([HOST, PRELUDE, script], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            for line in p.stdout:
                if not line.startswith("["):         # Berry's own error text
                    print("berry:", line.rstrip())
                    continue
                p.stdin.write(json.dumps(self._answer(json.loads(line))) + "\n")
                p.stdin.flush()
            self.error = p.stderr.read()
            ok = p.wait(10) == 0 and not self.abort
        except Unplugged:
            p.kill()
            p.wait()
            self.lock = "recovery" if self.lock == "committed" or self.lock == "failed" else self.lock
            return False
        finally:
            for f in (p.stdin, p.stdout, p.stderr):
                try:
                    f.close()
                except BrokenPipeError:
                    pass
        if self.committed:
            self.lock = "idle" if ok else "failed"
        return ok

    def stop(self):
        """The Stop button."""
        if self.committed:
            self.abort = True
        else:
            self.killed = True

    def _answer(self, call):
        name, args = call[0], call[1:]
        try:
            if self.killed:
                raise Raise("killed", "script stopped by request")
            return {"v": getattr(self, "do_" + name)(*args)}
        except Raise as exc:
            return {"raise": exc.kind, "msg": str(exc)}

    # ---- the bus ---------------------------------------------------------

    def do_flash_can_send(self, can_id, data, ext):
        data = bytes.fromhex(data)
        assert can_id == 0xFFFFE and ext and len(data) == 8
        if data[0] == 0x7A and data[1] in (0x38, 0x3E):
            assert self.committed, "wrote or erased before flash_commit"
        assert data[:2] != b"\x7A\x3B" or (self.committed and self.may_unlock), "unlocked the boot area"
        what = self.on_send(data)
        self.ecu.receive(1000, 0)          # what has arrived so far...
        self.ecu.clear_rx()                # ...is dropped by the send
        self.sent.append(data)
        if what != "lose":
            self.ecu.send(CanFrame(can_id, data, extended=True))
        return True

    def do_flash_can_recv(self, timeout_ms, ids):
        start = time.monotonic()
        real = min(timeout_ms / 1000.0, ANSWER_WAIT_S)
        while True:
            left = real - (time.monotonic() - start)
            got = self.ecu.receive(1, max(0, int(left * 1000)))
            if got and self.on_reply(bytes(got[0].data)) == "lose":
                continue
            if got and ids is not None and got[0].can_id not in (ids if isinstance(ids, list) else [ids]):
                continue
            if got:
                return [got[0].can_id, bytes(got[0].data).hex()]
            if left <= 0 or (self.ecu.proc is not None and self.ecu.proc.poll() is not None):
                break                      # nothing, or the ECU has no power
        self.clock_us += max(0.0, timeout_ms / 1000.0 - (time.monotonic() - start)) * 1e6
        return None

    def do_can_send(self, bus, can_id, data, wake, ext):
        if self.lock != "idle":
            raise Raise("obd_error", "an ECU flash holds the bus")
        data = bytes.fromhex(data)
        assert can_id == 0xFFFFE and ext and not wake and len(data) == 8
        if bus == "can":
            self.ecu.send(CanFrame(can_id, data, extended=True))
            return True
        assert bus == "ms"
        self.do_sleep_ms(400)
        car = getattr(self.ecu, "car", None)
        if car is None or self.body_deaf:
            self.body_deaf = max(0, self.body_deaf - 1)
            return False
        car.body(data)
        return True

    # ---- the card ----------------------------------------------------------

    def do_flash_file_size(self, path):
        assert path.startswith("/sd/")
        return len(self.sd[path]) if path in self.sd else None

    def do_flash_file_read(self, path, off, n):
        assert path.startswith("/sd/") and 1 <= n <= 4096
        if path not in self.sd:
            return None
        return self.sd[path][off:off + n].hex()

    def do_flash_file_write(self, path, data, append):
        assert path.startswith("/sd/") and not self.committed
        data = bytes.fromhex(data)
        assert 0 < len(data) <= 4096
        self.sd[path] = (self.sd[path] if append else b"") + data
        return True

    # ---- the run ---------------------------------------------------------

    def do_flash_commit(self, label):
        self.committed = True
        self.lock = "committed"
        return True

    def do_flash_abort_requested(self):
        return self.abort

    def do_flash_state(self, s):
        assert s in ("untouched", "loader", "unknown")
        self.states.append(s)

    def do_flash_phase(self, s):
        self.phases.append(s)

    def do_flash_progress(self, a, b):
        assert 0 <= a <= b
        self.progress = (a, b)

    def do_flash_log(self, s):
        assert len(s) <= 120, "the WiCAN cuts log lines at 120 characters: " + s
        self.log.append(s)

    def do_flash_param(self, name):
        return self.params.get(name)

    def do_flash_micros(self):
        return int((time.monotonic() - self.t0) * 1e6 + self.clock_us)

    def do_millis(self):
        return self.do_flash_micros() // 1000

    def do_sleep_ms(self, n):
        if self.real_time:
            time.sleep(n / 1000.0)
            return
        self.clock_us += n * 1000
