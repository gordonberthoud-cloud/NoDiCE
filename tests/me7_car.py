"""A pretend P2 / P80 car for the tests: an adapter with an engine network at one
speed, an ME7 engine ECU on it and a central module.

The ECU is written from the disassembly of the real bootloader and loader, not
from NoDiCE's code: what they accept, what they answer, and the traps (an address
outside the loader's areas gives sum 0, erase only at 0x8000, no 0xBC).
"""

import struct
import time

from nodice.j2534 import constants as c
from nodice.j2534.errors import J2534Error
from nodice.platforms import me7

ECU, D2 = 0x7A, 0xFFFFE
RAM = (0x300000, 0x320000)
LOADER = 0x31C000


def table(image, count=12):
    """Put a good checksum table over the image."""
    step = 0x2000
    for i in range(count):
        a = 0 if i == 0 else 0x20000 + (i - 1) * step
        b = 0x1FF if i == 0 else a + step - 1
        total = sum(struct.unpack_from(f"<{(b + 1 - a) // 2}H", image, a)) & 0xFFFFFFFF
        struct.pack_into("<IIII", image, 0x1F810 + i * 16, a, b, total, ~total & 0xFFFFFFFF)
    struct.pack_into("<IIII", image, 0x1F810 + count * 16, 0x44444444, 0x44444444, 0, 0)


def image(size=me7.FULL, name=b"X4XT ME7_500 5XWR", seed=1):
    out = bytearray((i * 7 + i // 251 + seed) & 0xFF for i in range(0x4000)) * (size // 0x4000)
    out[0x1F000:0x20000] = b"\x44" * 0x1000
    out[0x8000:0x8002] = b"\xFA\x00"
    out[0x18735:0x18735 + len(name)] = name
    out[0x30000:0x31000] = b"\xFF" * 0x1000                 # a blank piece
    out[me7.MARKERS[size]:me7.MARKERS[size] + 2] = b"\x83\x83"
    table(out)
    return bytes(out)


def add(total, b):
    total += b
    return total - 0xFF if total > 0xFF else total


class Ecu:
    def __init__(self, flash=None, chip_known=True):
        self.flash = bytearray(flash if flash is not None else image())
        self.chip_known = chip_known
        self.mode, self.addr, self.ram = "app", None, {}
        self.events = []
        self.writes = 0
        self.fail_write_at = None                          # a flash address that doesn't take
        self.logged = []

    # -- memory as the loader sees it
    def _flash_ok(self, a):
        return self.chip_known and (0x8000 <= a < 0xE000 or 0x10000 <= a < 0x100000)

    def _byte(self, a):
        if RAM[0] <= a < 0x31C000:
            return self.ram.get(a, 0)
        return self.flash[a % len(self.flash)] if self._flash_ok(a) else None

    def _sum(self, a, end):
        if self.mode == "pbl":
            return self._total(self.ram.get(x, 0) if RAM[0] <= x < RAM[1] else None for x in range(a, end))
        return self._total(self._byte(x) for x in range(a, end))

    @staticmethod
    def _total(values):
        total = 0
        for v in values:
            if v is None:
                return 0
            total = add(total, v)
        return total

    def __call__(self, d):
        """The answers (lists of bytes) to one frame."""
        if d[0] == 0xFF:
            if d[1] == 0x86 and self.mode == "app":
                self.mode = "sleep"; self.events.append("sleep")
            elif d[1] == 0xC8:
                self.events.append("wake")
                self.mode = "app" if self.starts() else "sleep"
            return []
        if d[0] != ECU:
            return self.app(d) if self.mode == "app" and d[0] & 0xC0 == 0xC0 else []
        if self.mode in ("app",):
            return []
        cmd, arg = d[1], int.from_bytes(d[2:6], "big")
        if cmd == 0xC0:
            self.mode = "pbl"; self.events.append("pbl")
            return [[0xC6, 0, 0, 0, 0, 4, 4]]
        if self.mode == "sleep":
            return []
        if cmd == 0x9C:
            self.addr = arg
            return [[0x9C, *d[2:6]]]
        if cmd == 0xB4:
            return [[0xB1, self._sum(self.addr, arg)]]
        if 0xA9 <= cmd <= 0xAE:
            return self._write(bytes(d[2:2 + cmd - 0xA8]))
        if cmd == 0xA0 and self.mode == "pbl":
            assert self.addr == LOADER, hex(self.addr)
            self.mode = "sbl"; self.events.append("loader")
            return [[0xA0]]
        if cmd == 0xF8 and self.mode == "sbl":
            if self.addr != 0x8000 or not self.chip_known:
                return [[0xF9, 0x02]]
            self.events.append("erase")
            self.flash[0x8000:] = b"\xFF" * (len(self.flash) - 0x8000)
            return [[0xF9, 0x01], [0xF9, 0x01], [0xF9, 0x00]]
        raise AssertionError(f"this loader doesn't know command {cmd:02X}")

    def _write(self, data):
        if self.mode == "pbl":
            if not RAM[0] <= self.addr < RAM[1]:
                return [[0xA9, 0x02]]
            for b in data:
                self.ram[self.addr] = b; self.addr += 1
            return []
        for i, b in enumerate(data):
            a = self.addr + i
            if not self._flash_ok(a) or a >= len(self.flash) or self.flash[a] != 0xFF:
                return [[0xA9, 0x02]]
        assert self.addr % 2 == 0 and len(data) % 2 == 0, "the flash takes whole words"
        for i, b in enumerate(data):
            if self.addr + i != self.fail_write_at:
                self.flash[self.addr + i] = b
        self.addr += len(data)
        self.writes += 1
        return [[0xA9, 0x01], [0xA9, 0x00]] if self.writes % 5000 == 0 else []

    def starts(self):
        at = me7.MARKERS[len(self.flash)]
        return self.flash[0x8000] in (0xFA, 0xEA) and self.flash[at:at + 2] == b"\x83\x83"

    # -- the running software and the central module: D2 requests
    VIN = b"YV1SJ527542123456"

    def app(self, d):
        ecu, n = d[1], (d[0] & 7)
        req = d[2:1 + n]
        if ecu == 0x50 and req == b"\xB9\xFB":
            return ("d2", 0x50, b"\xF9\xFB" + self.VIN)
        if ecu == 0x50 and req == b"\xB9\xFC":
            return ("d2", 0x50, b"\xF9\xFC" + bytes(range(1, 20)))
        if ecu == ECU and req == b"\xB9\xF0":
            return ("d2", ECU, b"\xF9\xF0" + bytes.fromhex("30684626" "08677001"))
        if ecu == ECU and req == b"\xAE\x11":
            return ("d2", ECU, b"\xEE\x11\x22\x00")
        if ecu == ECU and req == b"\xAA\x00":
            self.logged = []
            return ("d2", ECU, b"\xEA\x00")
        if ecu == ECU and req[:2] == b"\xAA\x50":
            self.logged.append((int.from_bytes(req[2:5], "big"), req[5]))
            return ("d2", ECU, b"\xEA\x50")
        if ecu == ECU and req == b"\xA6\xF0\x00\x01":
            return ("d2", ECU, b"\xE6\xF0\x00" + b"".join((i + 1).to_bytes(s, "big")
                                                          for i, (_, s) in enumerate(self.logged)))
        return []


def d2_frames(ecu, body):
    """A D2 answer cut into frames."""
    logical = bytes([ecu]) + body
    out, i, n = [], 0, 0
    while i < len(logical):
        part = logical[i:i + 7]
        first, last = i == 0, i + 7 >= len(logical)
        head = 0x08 | (0x80 if first else 0) | (0x40 if last else n) | (len(part) if first or last else 0)
        out.append(bytes([head & 0xFF]) + part.ljust(7, b"\0"))
        n = (n + 1) % 8
        i += 7
    return out


class Channel:
    def __init__(self, car, protocol, flags, baud):
        self.car, self.protocol, self.flags, self.baud = car, protocol, flags, baud
        self.rx, self.open, self.pins, self.everything = [], True, None, False

    def set_config(self, params):
        self.car.log.append(("config", self.protocol, tuple(params)))
        self.pins = dict(params).get(c.J1962_PINS, self.pins)

    def start_pass_filter(self, mask, pattern):
        self.everything = self.everything or not any(mask)

    def start_periodic(self, data, every, flags=0):
        self.car.log.append(("periodic", self.protocol, bytes(data), every))
        self.car.bridge = True
        return 1

    def clear_rx_buffer(self):
        self.rx.clear()

    def clear_tx_buffer(self):
        pass

    @property
    def engine_bus(self):
        return self.pins != 0x030B

    def write(self, can_id, payload, extended=True, timeout=200):
        self.write_many([(can_id, payload, extended)], timeout)

    def write_many(self, frames, timeout=200):
        for can_id, payload, _ext in frames:
            self.car.sent.append((self.baud, bytes(payload)))
            if not self.engine_bus:
                continue
            if self.baud != self.car.baud:
                self.car.wrong_speed += 1
                continue
            answers = self.car.ecu(bytes(payload)) if can_id == D2 else []
            if isinstance(answers, tuple):
                self.rx += [(0x01200021, f) for f in d2_frames(answers[1], answers[2])]
            else:
                self.rx += [(0x01200021, bytes([ECU, *a]).ljust(8, b"\0")) for a in answers]

    def read(self, max_msgs=16, timeout=100):
        if self.everything and self.engine_bus and self.baud == self.car.baud and self.car.talks():
            return [(0x0062E0F0 + i, bytes(8)) for i in range(min(3, max_msgs))]
        got, self.rx = self.rx[:max_msgs], self.rx[max_msgs:]
        if not got and timeout:
            time.sleep(0.001)
        return got

    def disconnect(self):
        self.open = False


class Car:
    """The adapter and what's behind it. Use as nodice.j2534.shared's library."""

    def __init__(self, baud=500000, ecu=None, kline=True, ignition=True, needs_bridge=False):
        self.baud, self.ecu = baud, ecu or Ecu()
        self.kline, self.ignition, self.needs_bridge = kline, ignition, needs_bridge
        self.bridge = False
        self.wrong_speed = 0
        self.sent, self.log, self.channels = [], [], []

    dll_path = "pretend"

    def talks(self):
        return self.ignition and (self.bridge or not self.needs_bridge)

    def connect(self, protocol, flags, baud):
        self.log.append(("connect", protocol, flags, baud))
        if protocol == c.ISO9141 and not self.kline:
            raise J2534Error("This adapter can't do this", code=0x03)
        ch = Channel(self, protocol, flags, baud)
        self.channels.append(ch)
        return ch
