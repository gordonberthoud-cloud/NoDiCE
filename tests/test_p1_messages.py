"""Every message a P1 car gets from the main jobs, and how the adapter is set up for
them, is what NoDiCE v0.6.4 sent (that version has flashed and read a real car).

The hashes below were made by running this file against v0.6.4's code. When one
changes, work out why before changing it here: a P1 is being sent something new."""

import hashlib
import os
import random
import tempfile
import unittest
from unittest import mock

from nodice import operations as ops
from nodice.can.frame import CanFrame
from nodice.logging_params import LogParameter
from tests import me7_car
from tests.test_me9_flash import FakeMe9

V064 = {
    "read": ("d1d587bdfb0718b4", 3897),
    "flash": ("81b25e0887da01aa", 12773),
    "the rest": ("d6f7ab480d79d0c7", 19),
}


class P1Ecu(me7_car.Ecu):
    """The boot code's part (upload and start), then FakeMe9 as the loader."""

    VIN = b"YV1MW682582123456"

    def __init__(self):
        super().__init__(b"\0")
        self.me9 = FakeMe9()

    def starts(self):
        return True

    def __call__(self, d):
        if self.mode == "sbl" and d[0] == 0x7A:
            self.me9.send(CanFrame(0xFFFFE, d))
            got, self.me9.queue = [q[1:] for q in self.me9.queue], []
            return got
        if self.mode == "pbl" and d[0] == 0x7A:
            cmd, arg = d[1], int.from_bytes(d[2:6], "big")
            if cmd == 0xB4:
                return [[0xB1, self._total(self.ram[a] for a in range(self.addr, arg))]]
            if cmd == 0xA0:
                self.mode = "sbl"
                return [[0xA0]]
            if 0xA9 <= cmd <= 0xAE:
                for i, b in enumerate(d[2:2 + cmd - 0xA8]):
                    self.ram[self.at + i] = b
                self.at += cmd - 0xA8
                return []
            if cmd == 0x9C:
                self.at = arg
        return super().__call__(d)


class Device:
    name, function_library = "pretend", "pretend"


class SameMessages(unittest.TestCase):
    def setUp(self):
        self.car = me7_car.Car(ecu=P1Ecu())
        real = ops.d2.messages.set_dim_time
        for target, name, value in (
                (ops, "RECORD_TRAFFIC", False), (ops, "HS_BAUDRATE", 500000),
                (ops, "CLOCK_SETTLE_S", 0), (ops, "CLOCK_GAP_S", 0),
                (ops.j2534.shared, "acquire", lambda _p: self.car), (ops.j2534.shared, "release", lambda _l: None),
                (ops.d2.messages, "set_dim_time", lambda _h, _m: real(12, 34)),
                (ops.d2.bootloader, "fall_asleep", lambda chans: [
                    ch.send(CanFrame(0xFFFFE, bytes([0xFF, 0x86, 0, 0, 0, 0, 0, 0]), extended=True)) for ch in chans])):
            p = mock.patch.object(target, name, value)
            p.start(); self.addCleanup(p.stop)
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)

    def path(self, name):
        return os.path.join(self.dir.name, name)

    def same(self, job):
        now = hashlib.sha256(repr((self.car.log, self.car.sent)).encode()).hexdigest()[:16], len(self.car.sent)
        self.assertEqual(now, V064.get(job), job)

    def test_read(self):
        for plat in ("P1", None):
            self.car.log.clear(); self.car.sent.clear(); self.car.ecu = P1Ecu()
            ops.dump_regions(Device, 0x7A, [(0x20000, 0x20300), (0x1FFF00, 0x200000)], self.path("r"), 0x200000,
                             platform=plat)
            self.same("read")

    def test_flash(self):
        data = random.Random(5).randbytes(0x10000)
        image = b"\xFF" * 0x1E0000 + data + b"\xFF" * 0x10000
        with open(self.path("f.bin"), "wb") as fh:
            fh.write(image)
        ops.flash_firmware(Device, 0x7A, self.path("f.bin"), start=0x1E0000, platform="P1")
        self.assertEqual(bytes(self.car.ecu.me9.mem[0x1E0000 + i] for i in range(0x10000)), data)
        self.same("flash")

    def test_the_rest(self):
        ops.wakeup(Device)
        ops.read_identity(Device, platform="P1")
        ops.read_volvo_dtcs(Device)
        ops.set_clock(Device)
        got = []
        ops.logger_session(Device, [LogParameter(name="nmot_w", addr=0x7FB000, size=2)], None, platform="P1").run(
            on_values=got.append, should_stop=lambda: len(got) >= 2)
        self.same("the rest")


if __name__ == "__main__":
    unittest.main()
