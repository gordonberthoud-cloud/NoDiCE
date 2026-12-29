"""A pretend ELM327-type adapter: its command line, in front of a pretend engine
bus (and a body bus, if it knows the ST commands). Written from ELM Electronics'
data sheet and OBDLink's manual.
"""

import re
import threading
import time

from nodice.ble_http import LinkError
from nodice.can.frame import CanFrame
from nodice.elm_link import ElmAdapter
from nodice.protocols.d2.bootloader import checksum8

from tests.fastloader_sim import SimEcu
from tests.test_wican_log import LogEcu
from tests.wican_adapter_host import REPLY_ID, BusCar


class ElmCar(BusCar):
    """The engine bus: modules that answer requests, an ECU that keeps the
    Logger's list, and (`boot`) one whose bootloader and loader can be started."""

    def __init__(self, boot=None):
        super().__init__()
        self.logger, self.boot = LogEcu(), boot
        self.sleeping = False
        self.long = True                       # does the ECU take the Logger's list?
        self.uds = None                        # an ECU of another kind of car: UdsEcu

    def send(self, can_id, data, wide, bus="hs"):
        """Returns the frames that come back at once."""
        if bus == "ms":
            return self.frame("ms", can_id, data, wide)
        if self.uds is not None and can_id == self.uds.HEARS:
            return [(self.uds.SAYS, bytes(d)) for d in self.uds.frame(data)]
        out = self.frame("hs", can_id, data, wide)
        if out is None or can_id != 0xFFFFE:
            return out
        if self.long and data[0] & 0xC0 == 0xC0 and data[1] == 0x7A and data[2] in (0xAA, 0xA6):
            self.logger.rx = []
            self.logger.send(CanFrame(can_id, data, extended=True))
            out = [(f.can_id, f.data) for f in self.logger.rx if f.can_id == REPLY_ID]
        if data[0] == 0xFF:
            self.sleeping = data[1] == 0x86
        if self.boot is not None and data[0] < 0x80 or data[0] == 0xFF:
            self.boot and self.boot.send(CanFrame(can_id, data, extended=True))
        return out

    def later(self):
        """What else came in meanwhile."""
        if self.boot is None:
            return []
        return [(f.can_id, f.data) for f in self.boot.receive(1000, 0)]


class VolvoLoader:
    """An ECU's bootloader or Volvo's loader for it. Data goes through a buffer
    of `room` frames that takes `slow` seconds a frame to empty: with two places
    left it says "wait", at half "go on". What doesn't fit is lost."""

    def __init__(self, module=0x7A, room=32, slow=0.0):
        self.module, self.room, self.slow = module, room, slow
        self.mem, self.at, self.write, self.rx = {}, 0, 0, []
        self.held, self.ready, self.waits, self.lost, self.fullest = [], 0.0, 0, 0, 0
        self.waiting, self.erased = False, []

    def _say(self, *data):
        self.rx.append(CanFrame(REPLY_ID, bytes([self.module, *data]).ljust(8, b"\0"), extended=True))

    def _empty(self):
        now = time.monotonic()
        while self.held and now >= self.ready + self.slow:
            self.ready += self.slow
            data = self.held.pop(0)
            for b in data:
                self.mem[self.write] = b
                self.write += 1
        if self.waiting and len(self.held) <= self.room // 2:
            self.waiting = False
            self._say(0xA9, 0)

    def send(self, frame):
        d = bytes(frame.data)
        self._empty()
        if d[0] != self.module:
            return
        cmd, arg = d[1], int.from_bytes(d[2:6], "big")
        if 0xA9 <= cmd <= 0xAE:
            if len(self.held) >= self.room:
                self.lost += 1
                return
            if not self.held:
                self.ready = time.monotonic()
            self.held.append(d[2:2 + cmd - 0xA8])
            self.fullest = max(self.fullest, len(self.held))
            if len(self.held) >= self.room - 2 and not self.waiting:
                self.waiting, self.waits = True, self.waits + 1
                self._say(0xA9, 1)
            return
        while self.held:                       # (its main loop gets to a command after the data)
            self._empty()
        if cmd == 0xC0:
            self._say(0xC6)
        elif cmd == 0x9C:
            self.at = self.write = arg
            self._say(*d[1:6])
        elif cmd == 0xA0:
            self._say(0xA0)
        elif cmd == 0xF8:
            self.erased.append(self.at)
            self._say(0xF9, 1)
            self._say(0xF9, 0)
        elif cmd == 0xB4:
            self._say(0xB1, checksum8([self.mem.get(a, 0xFF) for a in range(self.at, arg)]))

    def receive(self, _most, _timeout):
        self._empty()
        out, self.rx = self.rx, []
        return out


class UdsEcu:
    """The engine ECU of a car that speaks UDS: long messages both ways, in blocks of `block` frames."""

    HEARS, SAYS = 0x18DA10F1, 0x18DAF110

    def __init__(self, vins=9, block=8, silent=()):
        self.vins, self.block, self.silent = vins, block, silent     # how many VINs it says at once
        self.message, self.left, self.count, self.out = b"", 0, 0, []
        self.written, self.asked = bytearray(), []

    def frame(self, d):
        kind = d[0] >> 4
        if kind == 0:
            return self._answer(d[1:1 + d[0]])
        if kind == 1:
            self.message, self.left, self.count = d[2:], ((d[0] & 15) << 8 | d[1]) - 6, 0
            return [bytes([0x30, self.block, 0, 0, 0, 0, 0, 0])]
        if kind == 3:
            out, self.out = self.out, []
            return out
        self.message, self.left, self.count = self.message + d[1:], self.left - 7, self.count + 1
        if self.left <= 0:
            return self._answer(self.message[:self.left or None])
        if self.block and self.count % self.block == 0:
            return [bytes([0x30, self.block, 0, 0, 0, 0, 0, 0])]
        return []

    def _answer(self, ask):
        self.asked.append(bytes(ask))
        sid = ask[0]
        if sid in self.silent:
            return []
        # 0x31 = Routine Control: the flash erases each region (routine 0xFF00)
        # before the download, so echo the sub-function + routine id positively
        # (71 01 FF 00 ..), as a real UDS ECU does.
        said = {0x10: ask[1:2], 0x27: ask[1:2] + bytes(3), 0x31: ask[1:4],
                0x34: b"\x20\x01\x02", 0x37: b""}.get(sid)
        if sid == 0x22 and ask == b"\x22" + b"\xF1\x90" * (len(ask) // 2) and len(ask) // 2 <= self.vins:
            said = b"\xF1\x90YV1MW682X72123456" * (len(ask) // 2)
        if sid == 0x36:
            self.written += ask[2:]
            said = ask[1:2]
        said = bytes([0x7F, sid, 0x31]) if said is None else bytes([sid + 0x40]) + said
        if len(said) < 8:
            return [bytes([len(said)]) + said.ljust(7, b"\0")]
        self.out = [bytes([0x20 | n % 16]) + said[i:i + 7].ljust(7, b"\0")
                    for n, i in enumerate(range(6, len(said), 7), 1)]
        return [bytes([0x10 | len(said) >> 8, len(said) & 0xFF]) + said[:6]]


class PretendElm:
    """`unknown`: commands it doesn't know. `room`: frames that fit in its memory
    at once. `loses(n)`: is the n-th frame it hears lost? `lag`: seconds until a
    line has reached it. `stn`: what it says to STI (it knows the ST commands then)."""

    OK = r"AT(E[01]|S[01]|H[01]|CAF[01]|CFC[01]|AT[012]|AL|CSM[01]|R[01]|V[01]|TP[0-9A-C]|ST[0-9A-F]{2}|CP[0-9A-F]{2})"

    def __init__(self, car, unknown=(), room=10**6, loses=lambda n: False, lag=0.0, digit=True, chip="ELM327 v2.2",
                 volts="12.6V", stn=None):
        self.car, self.unknown, self.room, self.loses, self.lag = car, unknown, room, loses, lag
        self.digit, self.chip, self.volts = digit, chip, volts
        self.stn = stn
        self.write = None
        self.words, self.line = [], ""
        self.lock = threading.RLock()
        self.job, self.jobs, self.count = 0, 0, 0
        self.reset()

    def reset(self):
        self.echo, self.spaces, self.heads, self.format, self.answers = True, True, False, True, True
        self.protocol, self.wait, self.bus = "0", 0.2, "hs"
        self.passes = [(0, 0)]                 # STFPA
        self.priority, self.header, self.id, self.mask, self.exact = 0x18, 0xDB33F1, 0, 0, False
        self.quiet = True                      # doesn't acknowledge (CSM1)

    @property
    def wide(self):
        return self.protocol in ("7", "9", "32", "52")

    def say(self, text):
        if self.write:
            data = text.encode()
            for i in range(0, len(data), 20):
                self.write(data[i:i + 20])

    def feed(self, chunk):
        assert len(chunk) <= 20
        if self.lag:
            time.sleep(self.lag)
        with self.lock:
            for ch in chunk.decode("ascii"):
                if self.job:                   # any character ends what it's printing, and is dropped
                    self.job = 0
                    self.say("STOPPED\r\r>")
                    continue
                if ch != "\r":
                    self.line += ch
                    continue
                line, self.line = self.line.replace(" ", "").upper(), ""
                if self.echo:
                    self.say(line + "\r")
                self._command(line)

    def _command(self, word):
        self.words.append(word)
        assert not re.match(r"ATSP|ATPP|ATBRD|ST(?!D?I$|P\d\d$|FAC$|FPA)", word), f"{word} changes the adapter for good"
        if any(word.startswith(u) for u in self.unknown):
            self.say("?\r\r>"); return
        if word in ("ATZ", "ATI", "ATRV"):
            if word == "ATZ":
                self.reset()
            self.say(("\r\r" if word == "ATZ" else "") + (self.volts if word == "ATRV" else self.chip) + "\r\r>")
            return
        if self.stn and word in ("STI", "STDI"):
            self.say((self.stn if word == "STI" else "OBDLink MX+ r3.1") + "\r\r>"); return
        if self.stn and self._st(word):
            self.say("OK\r\r>"); return
        digits = 8 if self.wide else 3
        if re.fullmatch(self.OK, word):
            self._set(word[2:])
        elif re.fullmatch(rf"ATC[FM][0-9A-F]{{{digits}}}", word):
            setattr(self, "id" if word[3] == "F" else "mask", int(word[4:], 16))
        elif re.fullmatch("ATSH[0-9A-F]{6}" if self.wide else "ATSH[0-9A-F]{3}", word):
            self.header = int(word[4:], 16)
        elif word == "ATMA":
            self._run(None, 0); return
        elif re.fullmatch(r"([0-9A-F]{2}){1,8}[0-9A-F]?", word) and (self.digit or not len(word) % 2):
            self._run(bytes.fromhex(word[:len(word) // 2 * 2]), int(word[-1], 16) if len(word) % 2 else 0); return
        else:
            self.say("?\r\r>"); return
        self.say("OK\r\r>")

    def _st(self, word):
        if word in ("STP31", "STP32", "STP51", "STP52"):
            self.protocol, self.id, self.mask = word[3:], 0, 0xFFFFFFFF     # as if set for something else
            self.bus = "ms" if word[3] == "5" else "hs"
        elif word == "STFAC":
            self.passes = []
        elif word.startswith("STFPA"):
            pattern, mask = word[5:].split(",")
            assert len(pattern) == len(mask) and len(mask) % 2 == 0
            self.passes.append((int(pattern.ljust(8, "0"), 16), int(mask.ljust(8, "0"), 16)))
        else:
            return False
        return True

    def _set(self, word):
        on = word[-1] == "1"
        if word[0] == "E": self.echo = on
        elif word[:2] == "ST": self.wait = int(word[2:], 16) * 0.004
        elif word[0] == "S": self.spaces = on
        elif word[0] == "H": self.heads = on
        elif word[0] == "R": self.answers = on
        elif word[0] == "V": self.exact = on
        elif word[:3] == "CAF": self.format = on
        elif word[:3] == "CSM": self.quiet = on
        elif word[:2] == "TP": self.protocol, self.id, self.mask, self.bus = word[2:], 0, 0, "hs"
        elif word[:2] == "CP": self.priority = int(word[2:], 16)

    def _run(self, data, most):
        assert self.heads and not self.format and self.protocol in ("6", "7", "8", "9", "31", "32", "51", "52")
        said = []
        if data is not None:
            self.car.later()                   # what came while it was typing is gone
            can_id = self.priority << 24 | self.header if self.wide else self.header
            said = self.car.send(can_id, data if self.exact else data.ljust(8, b"\0"), self.wide, self.bus)
            if said is None:
                self.say("CAN ERROR\r\r>"); return
            if not self.answers:
                self.say(">"); return
        self.jobs += 1
        self.job = job = self.jobs
        threading.Thread(target=self._listen, args=(job, list(said), data is None, most), daemon=True).start()

    def _show(self, can_id, data):
        raw = f"{can_id:08X}" if self.wide else f"{can_id:03X}"
        self.say(raw + bytes(data).hex().upper() + "\r")

    def _listen(self, job, frames, always, most):
        heard, last = 0, time.monotonic()
        while True:
            with self.lock:
                if self.job != job:
                    return
                frames += self.car.later() + ([] if self.car.sleeping else self.car.chatter[self.bus])
                fits, room = [f for f in frames if (f[0] ^ self.id) & self.mask == 0
                              and any((f[0] ^ p) & m == 0 for p, m in self.passes)], self.room
                frames = []
                for f in fits:
                    self.count += 1
                    if self.loses(self.count):
                        continue
                    if not room:
                        self.job = 0
                        self.say("BUFFER FULL\r\r>"); return
                    room -= 1
                    self._show(*f)
                    heard, last = heard + 1, time.monotonic()
                    if heard == most:
                        self.job = 0
                        self.say("\r>"); return
                if not always and time.monotonic() - last > self.wait:
                    self.job = 0
                    self.say(("" if heard else "NO DATA\r") + "\r>"); return
            time.sleep(0.002)


class Link:
    """What ElmBle is on a real PC, with the pretend adapter behind it."""

    def __init__(self, elm, silent=0):
        self.elm, self.silent, self.closed = elm, silent, False

    def open_streams(self, on_data, on_lost):
        for _ in range(self.silent):               # characteristics that turn out to be something else
            yield Stream(lambda chunk: None)
        self.on_lost = on_lost
        self.elm.write = on_data
        self.elm.line, self.elm.job = "", 0
        yield Stream(self._send)

    def _send(self, chunk):
        if self.closed:
            raise LinkError("the Bluetooth connection dropped")
        self.elm.feed(chunk)

    def drop(self):
        self.close()
        self.on_lost("the Bluetooth connection dropped")

    def close(self):
        self.closed, self.elm.write = True, None
        self.elm.job = 0                           # or its thread listens on until the last test


class Stream:
    def __init__(self, send):
        self.send = send

    def close(self):
        pass


class TestAdapter(ElmAdapter):
    """An ElmAdapter that opens the pretend one."""

    def open(self):
        ELMS[self.address].link = link = Link(ELMS[self.address], SILENT.get(self.address, 0))
        return link


TestAdapter.__test__ = False
ELMS, SILENT = {}, {}


def adapter(elm, title="VEEPEAK", silent=0):
    address = f"AA:BB:CC:DD:{len(ELMS) >> 8:02X}:{len(ELMS) & 0xFF:02X}"
    ELMS[address], SILENT[address] = elm, silent
    return TestAdapter("elm-ble", address, title)


__all__ = ["ElmCar", "PretendElm", "REPLY_ID", "SimEcu", "UdsEcu", "VolvoLoader", "adapter"]
