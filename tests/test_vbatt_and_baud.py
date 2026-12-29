"""Battery voltage reading, adapter sharing, read slicing, CAN baud rate and flash pause."""

import ctypes
import threading
import unittest
from unittest import mock

from nodice import vbatt
from nodice.j2534 import api, shared
from nodice.j2534 import constants as c
from nodice.platforms import p1
from nodice.platforms import registry as platforms


class Zones(unittest.TestCase):
    def test_ranges(self):
        self.assertIsNone(vbatt.zone(None))
        self.assertEqual(vbatt.zone(11.1), "bad")
        self.assertEqual(vbatt.zone(11.2), "okay")
        self.assertEqual(vbatt.zone(12.0), "okay")
        self.assertEqual(vbatt.zone(12.6), "good")
        self.assertEqual(vbatt.zone(14.4), "good")
        self.assertEqual(vbatt.zone(15.0), "okay")
        self.assertEqual(vbatt.zone(16.0), "bad")


class Monitor(unittest.TestCase):
    def test_poll_reports_reading_and_failure(self):
        seen = []
        readings = iter([12.5, RuntimeError("unplugged")])

        def reader(dll):
            v = next(readings)
            if isinstance(v, Exception):
                raise v
            return v
        m = vbatt.VoltageMonitor(lambda: "x.dll", seen.append, reader=reader)
        self.assertEqual(m.poll(), 12.5)
        self.assertEqual(m.fresh(), 12.5)
        self.assertIsNone(m.poll())
        self.assertEqual(seen, [12.5, None])

    def test_no_adapter_means_no_reading(self):
        m = vbatt.VoltageMonitor(lambda: None, lambda v: None, reader=lambda d: 13.0)
        self.assertIsNone(m.poll())


class _FakeLib:
    opened = 0

    def __init__(self, path):
        self.dll_path, self.lock, self.closed = path, threading.RLock(), False

    def load(self):
        return self

    def open(self):
        _FakeLib.opened += 1

    def close(self):
        self.closed = True

    def read_vbatt(self):
        return 12.345


class Sharing(unittest.TestCase):
    def test_one_open_shared_and_closed_by_last_user(self):
        _FakeLib.opened = 0
        with mock.patch.object(shared, "J2534Library", _FakeLib):
            a = shared.acquire("d.dll")
            b = shared.acquire_if_open("d.dll")
            self.assertIs(a, b)
            self.assertEqual(_FakeLib.opened, 1)
            self.assertEqual(vbatt.read_once("d.dll"), 12.35)   # borrows, doesn't reopen
            self.assertEqual(_FakeLib.opened, 1)
            shared.release(a)
            self.assertFalse(a.closed)
            shared.release(b)
            self.assertTrue(a.closed)
            self.assertFalse(shared.is_open("d.dll"))
            self.assertIsNone(vbatt.read_once("d.dll", open_if_idle=False))


class _SliceDll:
    """PassThruReadMsgs that times out a few times, then returns one frame."""

    def __init__(self, empty_reads):
        self.empty_reads, self.timeouts = empty_reads, []

    def PassThruReadMsgs(self, ch, arr, pnum, timeout):
        self.timeouts.append(timeout)
        if self.empty_reads:
            self.empty_reads -= 1
            return c.ERR_BUFFER_EMPTY
        msg = arr[0]
        msg.DataSize = 6
        for i, b in enumerate([0, 0, 0, 0x21, 0x7A, 0xC6]):
            msg.Data[i] = b
        ctypes.cast(pnum, ctypes.POINTER(ctypes.c_ulong))[0] = 1
        return 0


class ReadSlicing(unittest.TestCase):
    def _channel(self, dll):
        lib = api.J2534Library("x.dll")
        lib._dll = dll
        return api.J2534Channel(lib, 1, c.CAN, c.CAN_29BIT_ID, 500000)

    def test_long_wait_is_cut_into_short_slices(self):
        dll = _SliceDll(empty_reads=3)
        got = self._channel(dll).read(max_msgs=1, timeout=3000)
        self.assertEqual(got, [(0x21, bytes([0x7A, 0xC6]))])
        self.assertTrue(all(t <= api.J2534Channel.READ_SLICE_MS for t in dll.timeouts))
        self.assertEqual(len(dll.timeouts), 4)

    def _partial(self, rc, count, told=None):
        """A driver that has `count` frames when the wait ends, and says so with `rc`."""
        class Dll:
            def PassThruReadMsgs(self, ch, arr, pnum, timeout):
                for i in range(count):
                    arr[i].DataSize, arr[i].Timestamp = 6, 1000 + i
                    for j, b in enumerate([2, 0x12, 4, 0x98, i, 0xC6]):
                        arr[i].Data[j] = b
                if told is None:
                    ctypes.cast(pnum, ctypes.POINTER(ctypes.c_ulong))[0] = count
                return rc
        return self._channel(Dll())

    def test_a_batch_that_isnt_full_is_kept(self):
        for rc in (c.ERR_TIMEOUT, c.ERR_BUFFER_EMPTY, 0):
            for wait in (0, 100, 500):
                want = [(0x02120498, bytes([i, 0xC6])) for i in range(3)]
                self.assertEqual(self._partial(rc, 3).read(max_msgs=64, timeout=wait), want)
                self.assertEqual(self._partial(rc, 3).read_timed(max_msgs=64, timeout=wait),
                                 [f + (1000 + i,) for i, f in enumerate(want)])

    def test_nothing_is_nothing_even_if_the_driver_leaves_the_count(self):
        for rc in (c.ERR_TIMEOUT, c.ERR_BUFFER_EMPTY):
            ch = self._partial(rc, 0, told="unchanged")
            self.assertEqual((ch.read(max_msgs=64, timeout=60), ch.read_timed(max_msgs=64, timeout=0)), ([], []))

    def test_zero_timeout_is_one_call(self):
        dll = _SliceDll(empty_reads=99)
        self.assertEqual(self._channel(dll).read(timeout=0), [])
        self.assertEqual(dll.timeouts, [0])


class _Chan:
    def __init__(self, log):
        self.log = log

    def set_config(self, params):
        self.log.append(("cfg", list(params)))

    def start_pass_filter(self, m, p):
        pass

    def clear_rx_buffer(self):
        pass


class _Lib:
    def __init__(self):
        self.log = []

    def connect(self, proto, flags, baud):
        self.log.append(("connect", baud))
        return _Chan(self.log)


class BaudRate(unittest.TestCase):
    def test_explicit_baud_reaches_connect_and_data_rate(self):
        for baud, sp in ((500000, 80), (250000, 68), (125000, 68)):
            lib = _Lib()
            p1.open_d2_channel(lib, baudrate=baud)
            self.assertEqual(lib.log[0], ("connect", baud))
            cfg = dict(lib.log[1][1])
            self.assertEqual(cfg[c.DATA_RATE], baud)
            self.assertEqual(cfg[c.BIT_SAMPLE_POINT], sp)

    def test_default_is_500k(self):
        lib = _Lib()
        p1.open_d2_channel(lib)
        self.assertEqual(lib.log[0], ("connect", 500000))

    def test_platform_defaults(self):
        self.assertEqual(platforms.default_baud("P1"), 500000)
        self.assertEqual(platforms.default_baud("P2_250"), 250000)

    def test_only_can_speeds_offered(self):
        self.assertEqual(p1.CAN_BAUDRATES, (500000, 250000, 125000))


if __name__ == "__main__":
    unittest.main()


class _WriteDll:
    def __init__(self):
        self.calls = []

    def PassThruWriteMsgs(self, ch, arr, pnum, timeout):
        n = ctypes.cast(pnum, ctypes.POINTER(ctypes.c_ulong))[0]
        msgs = ctypes.cast(arr, ctypes.POINTER(api.PASSTHRU_MSG))
        self.calls.append((n, timeout, [bytes(msgs[i].Data[:msgs[i].DataSize]) for i in range(n)]))
        return 0


class BatchWrite(unittest.TestCase):
    def test_batch_goes_out_in_one_call_like_the_old_tool(self):
        from nodice.can.channel import J2534CanChannel
        from nodice.can.frame import CanFrame
        dll = _WriteDll()
        lib = api.J2534Library("x.dll")
        lib._dll = dll
        ch = J2534CanChannel(api.J2534Channel(lib, 1, c.CAN, c.CAN_29BIT_ID, 500000))
        frames = [CanFrame(0xFFFFE, bytes([0x7A, 0xAE, i, 0, 0, 0, 0, 0]), extended=True) for i in range(10)]
        ch.send_many(frames, 50000)
        self.assertEqual(len(dll.calls), 1)
        n, timeout, data = dll.calls[0]
        self.assertEqual((n, timeout), (10, 50000))
        self.assertEqual(data[3], bytes([0, 0x0F, 0xFF, 0xFE, 0x7A, 0xAE, 3, 0, 0, 0, 0, 0]))
