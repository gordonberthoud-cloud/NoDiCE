"""Flashing through the P1 ME9.0 SBL, against a fake that follows its disassembly."""

import os
import tempfile
import time
import unittest
from unittest import mock

from nodice import operations
from nodice.can.frame import CanFrame
from nodice.platforms import p1
from nodice.protocols.d2 import bootloader as bl


class FakeMe9(object):
    """Erase only at 0x20000/0x1E0000 (F9 01 then F9 00, else F9 02); writes need an erase
    (else A9 02); says A9 01 (busy) then A9 00 every 3rd batch; B4 -> B1 sum."""

    def __init__(self):
        self.mem, self.addr, self.ptr, self.erased = {}, None, None, False
        self.queue, self.frames_in_batch, self.batches = [], 0, 0

    def send(self, frame, timeout_ms=200):
        d = bytes(frame.data)
        if d[0] != 0x7A:
            return
        cmd, arg = d[1], int.from_bytes(d[2:6], "big")
        if cmd == 0x9C and p1.me9_sbl_range_problem(arg, 1) is None:
            self.addr = self.ptr = arg
            self.queue.append(d)
        elif cmd == 0xF8:
            if self.addr in (0x20000, 0x1E0000):
                self.erased = True
                self.mem = {}
                self.queue += [bytes([0x7A, 0xF9, 1, 0, 0, 0, 0, 0]), bytes([0x7A, 0xF9, 0, 0, 0, 0, 0, 0])]
            else:
                self.queue.append(bytes([0x7A, 0xF9, 2, 0, 0, 0, 0, 0]))
        elif 0xA9 <= cmd <= 0xAE:
            if not self.erased:
                self.queue.append(bytes([0x7A, 0xA9, 2, 0, 0, 0, 0, 0]))
                return
            for b in d[2:2 + cmd - 0xA8]:
                self.mem[self.ptr] = b
                self.ptr += 1
        elif cmd == 0xB4 and self.addr is not None:
            total = 0
            for a in range(self.addr, arg):
                total += self.mem.get(a, 0xFF)
                if total & 0xFFFF > 0xFF:
                    total = (total & 0xFF) + 1
            self.queue.append(bytes([0x7A, 0xB1, total & 0xFF, 0, 0, 0, 0, 0]))

    def send_many(self, frames, timeout_ms=200):
        for f in frames:
            self.send(f)
        self.batches += 1
        if self.batches % 3 == 0:
            self.queue += [bytes([0x7A, 0xA9, 1, 0, 0, 0, 0, 0]), bytes([0x7A, 0xA9, 0, 0, 0, 0, 0, 0])]

    def receive_one(self, timeout_ms=1000):
        return CanFrame(0x1, self.queue.pop(0), extended=True) if self.queue else None

    def clear_rx(self):
        self.queue.clear()


class Me9Erase(unittest.TestCase):
    def test_erase_all_waits_for_done(self):
        ecu = FakeMe9()
        bl.erase_me9(ecu, 0x7A)
        self.assertTrue(ecu.erased)

    def test_refusal_is_an_error_not_success(self):
        ecu = FakeMe9()
        with self.assertRaises(RuntimeError):
            bl.erase_me9(ecu, 0x7A, address=0x40000)


class Me9Write(unittest.TestCase):
    def test_write_and_verify(self):
        ecu = FakeMe9()
        bl.erase_me9(ecu, 0x7A)
        data = bytes((i * 13) & 0xFF for i in range(1000))
        done = []
        bl.write_me9(ecu, 0x7A, [(0x19AA00, data)], done.append)
        self.assertEqual(bytes(ecu.mem[0x19AA00 + i] for i in range(1000)), data)
        self.assertEqual(sum(done), 1000)

    def test_pause_point_runs_between_batches_and_write_still_verifies(self):
        ecu = FakeMe9()
        bl.erase_me9(ecu, 0x7A)
        data = bytes((i * 11) & 0xFF for i in range(500))
        pauses = []
        bl.write_me9(ecu, 0x7A, [(0x19AA00, data)], pause_point=lambda: pauses.append(1))
        self.assertEqual(bytes(ecu.mem[0x19AA00 + i] for i in range(500)), data)
        self.assertEqual(len(pauses), -(-500 // 60))   # one per 10-frame batch of 6 bytes

    def test_stop_while_paused_aborts_the_write(self):
        ecu = FakeMe9()
        bl.erase_me9(ecu, 0x7A)

        def stop():
            raise RuntimeError("stopped while paused")
        with self.assertRaises(RuntimeError):
            bl.write_me9(ecu, 0x7A, [(0x19AA00, bytes(200))], pause_point=stop)

    def test_blank_pieces_are_skipped_but_still_verified(self):
        ecu = FakeMe9()
        bl.erase_me9(ecu, 0x7A)
        data = bytearray(b"\xFF" * 0x3000)
        data[0x10:0x20] = b"\x11" * 16          # first 1 KB piece has data
        data[0x2400:0x2410] = b"\x22" * 16      # so does one near the end
        sent = []
        real = ecu.send_many
        ecu.send_many = lambda frames, t=200: (sent.extend(frames), real(frames, t))
        done = []
        bl.write_me9(ecu, 0x7A, [(0x40000, bytes(data))], done.append)
        self.assertEqual(sum(done), len(data))
        self.assertEqual(sum(f.data[1] - 0xA8 for f in sent), 2 * 0x400)   # only the two pieces
        self.assertEqual(bytes(ecu.mem.get(0x40000 + i, 0xFF) for i in range(len(data))), bytes(data))

    def test_skipped_area_that_isnt_blank_fails_verify(self):
        ecu = FakeMe9()
        bl.erase_me9(ecu, 0x7A)
        ecu.mem[0x40800] = 0x12                  # pretend the erase missed a byte
        with self.assertRaises(RuntimeError):
            bl.write_me9(ecu, 0x7A, [(0x40000, b"\x55" * 4 + b"\xFF" * 0xFFC)])

    def test_segments_are_aligned_to_the_flash_address(self):
        data = b"\xFF" * 0x200 + b"\x01" + b"\xFF" * 0xDFF    # starts 0x200 before a 1 KB boundary
        self.assertEqual(bl.nonblank_segments(0x40200, data), [(0, 0x600), (0xE00, 0x1000)])  # partial edge pieces always written
        self.assertEqual(bl.nonblank_segments(0x40000, b"\xFF" * 0x800), [])
        self.assertEqual(bl.nonblank_segments(0x40000, b"\x00" * 0x801), [(0, 0x801)])

    def test_verify_checks_each_64k_piece(self):
        ecu = FakeMe9()
        bl.erase_me9(ecu, 0x7A)
        data = bytes((i * 7) & 0xFF for i in range(0x24000))
        bl.write_me9(ecu, 0x7A, [(0x20000, data)])
        b4 = []
        orig_send = ecu.send
        def spy(frame, timeout_ms=200):
            if frame.data[1] == 0xB4:
                b4.append((ecu.addr, int.from_bytes(bytes(frame.data[2:6]), "big")))
            orig_send(frame, timeout_ms)
        ecu.send = spy
        bl.verify_me9(ecu, 0x7A, 0x20000, data)
        self.assertEqual(b4, [(0x20000, 0x30000), (0x30000, 0x40000), (0x40000, 0x44000)])

    def test_silent_write_failure_is_caught(self):
        # The SBL never reports a bad write; only the checksum shows it.
        ecu = FakeMe9()
        bl.erase_me9(ecu, 0x7A)
        data = bytes((i * 7) & 0xFF for i in range(0x20000))
        bl.write_me9(ecu, 0x7A, [(0x20000, data)])
        ecu.mem[0x35000] ^= 0x01
        with self.assertRaises(RuntimeError) as cm:
            bl.verify_me9(ecu, 0x7A, 0x20000, data)
        self.assertIn("0x30000-0x3FFFF", str(cm.exception))

    def test_write_without_erase_is_refused(self):
        with self.assertRaises(RuntimeError):
            bl.write_me9(FakeMe9(), 0x7A, [(0x20000, b"\x01" * 60)])


class MarkedEcu(FakeMe9):
    """Zeroes marker 2 and really erases just the block when told 0x1E0000."""

    def send(self, frame, timeout_ms=200):
        d = bytes(frame.data)
        if d[:2] == b"\x7A\xF8" and self.addr == 0x1E0000:
            kept = {a: b for a, b in self.mem.items() if not 0x1E0000 <= a < 0x1F0000}
            super().send(frame, timeout_ms)
            self.mem = kept
            return
        super().send(frame, timeout_ms)

    def marker(self):
        return bytes(self.mem.get(bl.ME9_MARKER_2 + i, 0xFF) for i in range(4))


class FailedFlash(unittest.TestCase):
    DATA = b"\x11" * 0x400 + b"\xFF" * 0x800 + b"\x5A" * 0x400      # ends with marker 2
    AT = 0x1F0000 - 0x1000

    def flash(self, ecu, data=DATA, at=AT):
        bl.erase_me9(ecu, 0x7A)
        with self.assertRaises(RuntimeError) as cm:
            bl.write_me9(ecu, 0x7A, [(at, data)])
        return str(cm.exception)

    def test_failed_verify_after_the_marker_unmarks_it(self):
        ecu = MarkedEcu()
        real = ecu.send_many
        lost = []
        def lose_one(frames, t=200):              # one lost frame early on, unnoticed
            if not lost:
                lost.append(frames.pop(3))
            real(frames, t)
        ecu.send_many = lose_one
        text = self.flash(ecu)
        self.assertIn("Verify failed", text)
        self.assertIn("Keep the power on and flash again straight away", text)
        self.assertIn("waits in its bootloader", text)
        self.assertEqual(ecu.marker(), b"\xFF" * 4)

    def test_says_so_when_it_cannot_be_unmarked(self):
        ecu = MarkedEcu()
        real = ecu.send
        def send(frame, t=200):
            real(frame, t)
            if bytes(frame.data[:2]) == b"\x7A\xB4":
                ecu.queue = [bytes([0x7A, 0xB1, 0x69, 0, 0, 0, 0, 0])]
        ecu.send = send
        text = self.flash(ecu)
        self.assertIn("may try to start it", text)
        self.assertIn("Keep the power on and flash again straight away", text)
        self.assertIn("Wait for power-up", text)

    def test_before_the_marker_nothing_more_is_erased(self):
        ecu = MarkedEcu()
        real = ecu.send_many
        ecu.send_many = lambda frames, t=200: real(frames[1:], t)
        erases = []
        send = ecu.send
        def spy(frame, t=200):
            if frame.data[1] == 0xF8:
                erases.append(ecu.addr)
            send(frame, t)
        ecu.send = spy
        text = self.flash(ecu, b"\x33" * 0x400, 0x20000)
        self.assertEqual(erases, [0x20000])
        self.assertIn("Keep the power on and flash again straight away", text)


class PoweredOn:
    """An ME9 whose software crashes: after `on_after` calls its power comes on,
    it listens for the sleep message for `window_s`, then it's gone for good."""

    def __init__(self, on_after=30, window_s=0.02):
        self.n, self.on_after, self.window_s = 0, on_after, window_s
        self.on_at, self.caught, self.queue, self.sleeps = None, False, [], 0

    def send(self, frame, timeout_ms=200):
        self.n += 1
        if self.n < self.on_after:
            raise RuntimeError("nobody confirmed the message")
        now = time.monotonic()
        self.on_at = self.on_at or now
        d = bytes(frame.data)
        if d[:2] == b"\xFF\x86":
            self.sleeps += 1
            self.caught |= now - self.on_at < self.window_s
        elif d[:2] == b"\x7A\xC0" and self.caught:
            self.queue.append(CanFrame(0x1, b"\x7A\xC6" + bytes(6), extended=True))

    def receive(self, max_frames=16, timeout_ms=100):
        got, self.queue = self.queue, []
        return got


class CatchAtPowerUp(unittest.TestCase):
    def test_caught(self):
        ecu, body = PoweredOn(), PoweredOn(on_after=1)
        self.assertTrue(bl.catch_at_power_up(ecu, [body], 0x7A, 5))
        self.assertGreaterEqual(body.sleeps, 6)              # before, and once it's caught

    def test_body_bus_sleeps_with_the_engine_bus_all_along(self):
        order = []
        class Bus:
            def __init__(self, name): self.name = name
            def send(self, frame, timeout_ms=200): order.append((self.name, timeout_ms))
            def receive(self, n=16, timeout_ms=100): return []
        bl.catch_at_power_up(Bus("hs"), [Bus("ms")], 0x7A, 1.1)
        self.assertEqual(order[0][0], "hs")
        ms = [t for name, t in order if name == "ms"]
        self.assertEqual(ms[:3], [100] * 3)
        self.assertGreaterEqual(len(ms), 6)
        self.assertEqual(set(ms[3:]), {0})                   # never holds up the engine bus

    def test_missed_and_stopped(self):
        self.assertIs(bl.catch_at_power_up(PoweredOn(window_s=-1), [], 0x7A, 0.3), False)
        self.assertIsNone(bl.catch_at_power_up(PoweredOn(), [], 0x7A, 5, should_stop=lambda: True))

    def test_job_wakes_the_car_only_when_not_caught(self):
        class Conn:
            ms = ms_error = None
            def __init__(self, ecu): self.can, self.buses = ecu, [ecu]
            def __enter__(self): return self
            def __exit__(self, *a): return False
        for window, want in ((0.5, True), (-1, False)):
            woken, log = [], []
            with mock.patch.object(operations, "D2Connection", lambda *a, **k: Conn(PoweredOn(window_s=window))), \
                    mock.patch.object(operations, "_new_recorder", lambda *a, **k: None), \
                    mock.patch.object(operations, "_wake_buses", lambda *a: woken.append(1)):
                self.assertIs(operations.wait_for_power_up(None, 0x7A, on_status=log.append, seconds=0.5), want)
            self.assertEqual(bool(woken), not want)
            self.assertEqual("Caught it" in log[-1], want)


class Me9Plan(unittest.TestCase):
    def _bin(self, size):
        path = os.path.join(tempfile.mkdtemp(), "fw.bin")
        with open(path, "wb") as fh:
            fh.write(bytes(i & 0xFF for i in range(size)))
        return path

    def test_full_image_is_cut_into_the_two_regions(self):
        plan = operations.flash_plan(0x7A, self._bin(0x200000))
        self.assertEqual(plan["regions"], [(0x20000, 0x90000), (0xA0000, 0x200000)])
        self.assertEqual(plan["bytes"], 0x1D0000)

    def test_partial_file_refused(self):
        with self.assertRaises(ValueError) as cm:
            operations.flash_plan(0x7A, self._bin(0x1000))
        self.assertIn("2 MB", str(cm.exception))

    def test_block_1e0000_writes_only_that_block(self):
        plan = operations.flash_plan(0x7A, self._bin(0x200000), start=0x1E0000)
        self.assertEqual(plan["regions"], [(0x1E0000, 0x1F0000)])
        self.assertFalse(plan["expect_refusal"])

    def test_custom_start_is_flagged_for_stock_sbl(self):
        plan = operations.flash_plan(0x7A, self._bin(0x200000), start=0x1C0000)
        self.assertEqual(plan["regions"], [(0x1C0000, 0x200000)])
        self.assertTrue(plan["expect_refusal"])
        with self.assertRaises(ValueError):
            operations.flash_plan(0x7A, self._bin(0x200000), start=0x95000)  # the gap

    def test_start_choices_for_built_in_sbl(self):
        self.assertEqual([a for _, a in operations.start_choices(0x7A)], [0x020000, 0x1E0000])

    def test_custom_refusal_is_reported_and_nothing_erased(self):
        ecu = FakeMe9()
        ecu.mem = {0x1C0000: 0x55}
        with self.assertRaises(RuntimeError) as cm:
            bl.erase_me9(ecu, 0x7A, address=0x1C0000)
        self.assertIn("refused", str(cm.exception))
        self.assertIn("Nothing was erased", str(cm.exception))
        self.assertFalse(ecu.erased)
        self.assertEqual(ecu.mem, {0x1C0000: 0x55})

    def test_cut_chunks(self):
        chunks = [(0x1D0000, b"a" * 0x10000), (0x1E0000, b"b" * 0x20000)]
        self.assertEqual(p1.cut_chunks(chunks, [(0x1E0000, 0x1F0000)]), [(0x1E0000, b"b" * 0x10000)])
        self.assertIsNone(p1.cut_chunks(chunks, [(0x20000, 0x90000)]))

    def test_vbf_coverage(self):
        self.assertTrue(p1.me9_vbf_covers_flash([(0x20000, b"x" * 0x70000), (0xA0000, b"x" * 0x160000)]))
        self.assertFalse(p1.me9_vbf_covers_flash([(0x19AA00, b"x" * 0x100)]))


if __name__ == "__main__":
    unittest.main()


class StartPbl(unittest.TestCase):
    class _Ecu:
        def __init__(self, answer_on):
            self.answer_on, self.asked, self.queue = answer_on, 0, []

        def send(self, frame, timeout_ms=200):
            if bytes(frame.data)[1] == 0xC0:
                self.asked += 1
                if self.asked >= self.answer_on:
                    self.queue.append(bytes([0x7A, 0xC6, 0, 0, 0, 0, 0, 0]))

        def receive_one(self, timeout_ms=1000):
            return CanFrame(0x1, self.queue.pop(0), extended=True) if self.queue else None

    def test_second_try_works(self):
        from unittest import mock
        ecu, notes = self._Ecu(answer_on=2), []
        with mock.patch.object(bl.time, "sleep"):
            bl.start_pbl(ecu, 0x7A, notes.append)
        self.assertEqual(ecu.asked, 2)
        self.assertEqual(len(notes), 1)

    def test_gives_up_with_a_plain_message(self):
        from unittest import mock
        ecu = self._Ecu(answer_on=99)
        with mock.patch.object(bl.time, "sleep"), self.assertRaises(RuntimeError) as cm:
            bl.start_pbl(ecu, 0x7A)
        self.assertEqual(ecu.asked, bl.PBL_TRIES)
        self.assertIn("ignition", str(cm.exception))
