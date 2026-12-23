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

    def send(self, can_id, data, wide, bus="hs"):
        """Returns the frames that come back at once."""
        if bus == "ms":
            return self.frame("ms", can_id, data, wide)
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
        self.closed, self.elm.write = True, None
        self.on_lost("the Bluetooth connection dropped")

    def close(self):
        self.closed, self.elm.write = True, None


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


__all__ = ["ElmCar", "PretendElm", "REPLY_ID", "SimEcu", "adapter"]
