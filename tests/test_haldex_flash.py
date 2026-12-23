"""Haldex (DEM, 0x1A) bootloader checksum read -- READ-ONLY, NEVER TESTED on a car.

No adapter and no car: a fake raw-CAN channel answers the D2 bootloader frames
the way the module's primary bootloader would. The point of these tests is the
safety contract, not that the read works on a real P1 Haldex (it has never been
tried):

  * entry is sleep-then-enter (FF 86, then C0) like every other D2 bootloader
    job -- NOT wake (FF C8), which makes modules LEAVE the bootloader;
  * the complete set of frames it can send is sleep (FF 86), enter (C0),
    set-address (9C), checksum (B4) and the closing wake (FF C8) -- never write
    (A8) or erase (F8);
  * it reconstructs memory one byte at a time from the checksum replies;
  * it stops at the FIRST unexpected answer, keeps the bytes already read, and
    sends no read command afterwards;
  * it wakes the bus again on success, on a refusal, on silence and on Stop.

The exact frames are asserted in every case. `fall_asleep` is shrunk to a single
FF 86 per bus so the sequence is checkable (the real one repeats it for ~2 s).
"""

import unittest
from contextlib import contextmanager

from nodice import operations
from nodice.can.frame import CanFrame
from nodice.protocols.d2 import bootloader
from nodice.protocols.d2.framing import D2_CAN_ID

SLEEP, WAKE, START, SET_ADDR, CHECKSUM, WRITE, ERASE = 0x86, 0xC8, 0xC0, 0x9C, 0xB4, 0xA8, 0xF8
HALDEX = operations.HALDEX_DEM
BCAST = 0xFF


def _u32(frame_data, i=2):
    return (frame_data[i] << 24) | (frame_data[i + 1] << 16) | (frame_data[i + 2] << 8) | frame_data[i + 3]


class FakeHaldexBootloader:
    """A raw-CAN channel standing in for the DEM's primary bootloader.

    `memory` maps address -> byte. `stop_at`, if set, makes the module stop
    answering the checksum from that address on (to exercise the bail path).
    `enter_bootloader=False` makes it ignore the C0. Every frame sent is kept
    in `self.sent`.
    """

    def __init__(self, memory, stop_at=None, enter_bootloader=True):
        self.memory = memory
        self.stop_at = stop_at
        self.enter_bootloader = enter_bootloader
        self.sent = []
        self._queue = []
        self._addr = 0

    def send(self, frame, timeout_ms=0):
        data = frame.data
        self.sent.append(bytes(data))
        ecu, cmd = data[0], data[1]
        if ecu == BCAST:                      # FF 86 sleep / FF C8 wake: no reply
            return
        if ecu != HALDEX:
            return
        if cmd == START:
            if self.enter_bootloader:
                self._reply([ecu, 0xC6])
        elif cmd == SET_ADDR:
            self._addr = _u32(data)
            self._reply([ecu, 0x9C])
        elif cmd == CHECKSUM:
            end = _u32(data)
            if self.stop_at is not None and self._addr >= self.stop_at:
                return                        # module went silent -> no 0xB1
            total = sum(self.memory.get(a, 0) for a in range(self._addr, end)) & 0xFF
            self._reply([ecu, 0xB1, total])

    def send_many(self, frames, timeout_ms=0):
        for f in frames:
            self.send(f, timeout_ms)

    def receive_one(self, timeout_ms=0):
        return self._queue.pop(0) if self._queue else None

    def clear_rx(self):
        self._queue.clear()

    def _reply(self, byte_list):
        payload = bytes(byte_list) + bytes(8 - len(byte_list))
        self._queue.append(CanFrame(D2_CAN_ID, payload, extended=True))


def _quick_sleep(channels, *a, **k):
    """One FF 86 per bus, instead of the real ~2 s repeat, so tests stay fast."""
    channels = channels if isinstance(channels, (list, tuple)) else [channels]
    for ch in channels:
        ch.send(CanFrame(D2_CAN_ID, bytes([0xFF, 0x86, 0, 0, 0, 0, 0, 0]), extended=True), 100)


@contextmanager
def _patched(channel):
    """Run read_haldex_flash against `channel`: fake connection, no recorder,
    no driver, and a one-shot sleep."""
    class _FakeConn:
        def __init__(self, *a, **k):
            self.can = channel
            self.ms = None
            self.ms_error = ""
            self.buses = [channel]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    saved = (operations.D2Connection, operations._new_recorder, bootloader.fall_asleep,
             bootloader.SET_ADDRESS_TRIES, bootloader.PBL_TRIES)
    operations.D2Connection = _FakeConn
    operations._new_recorder = lambda *a, **k: None
    bootloader.fall_asleep = _quick_sleep
    bootloader.SET_ADDRESS_TRIES = 1
    bootloader.PBL_TRIES = 2
    try:
        yield
    finally:
        (operations.D2Connection, operations._new_recorder, bootloader.fall_asleep,
         bootloader.SET_ADDRESS_TRIES, bootloader.PBL_TRIES) = saved


def _seq(sent):
    """(target, command) of every frame sent, in order."""
    return [(d[0], d[1]) for d in sent]


class EntryIsSleepThenEnter(unittest.TestCase):
    def test_full_frame_sequence_on_success(self):
        memory = {0: 0xFA, 1: 0x11, 2: 0x22, 3: 0x33}
        ch = FakeHaldexBootloader(memory)
        with _patched(ch):
            out = operations.read_haldex_flash(device=None, start=0, length=4)
        self.assertFalse(out["bailed"])
        self.assertEqual(out["data"], bytes([0xFA, 0x11, 0x22, 0x33]))
        # Exact frames: sleep, enter, then (set-address, checksum) per byte, then wake.
        self.assertEqual(_seq(ch.sent), [
            (BCAST, SLEEP), (HALDEX, START),
            (HALDEX, SET_ADDR), (HALDEX, CHECKSUM),
            (HALDEX, SET_ADDR), (HALDEX, CHECKSUM),
            (HALDEX, SET_ADDR), (HALDEX, CHECKSUM),
            (HALDEX, SET_ADDR), (HALDEX, CHECKSUM),
            (BCAST, WAKE),
        ])

    def test_never_wakes_before_entering(self):
        ch = FakeHaldexBootloader({i: i for i in range(4)})
        with _patched(ch):
            operations.read_haldex_flash(device=None, start=0, length=4)
        # The only FF C8 (wake) is the very last frame -- never before the C0.
        seq = _seq(ch.sent)
        self.assertEqual(seq[0], (BCAST, SLEEP))
        self.assertEqual(seq[-1], (BCAST, WAKE))
        self.assertNotIn((BCAST, WAKE), seq[:-1])

    def test_no_write_or_erase_ever(self):
        ch = FakeHaldexBootloader({i: 0x10 + (i % 5) for i in range(8)})
        with _patched(ch):
            operations.read_haldex_flash(device=None, start=0, length=8)
        for d in ch.sent:
            self.assertNotEqual(d[1], WRITE, "a write (0xA8) frame was sent")
            self.assertNotEqual(d[1], ERASE, "an erase (0xF8) frame was sent")


class StopsAtFirstUnexpectedAnswer(unittest.TestCase):
    def test_silence_bails_with_partial_data_then_only_wakes(self):
        ch = FakeHaldexBootloader({i: i & 0xFF for i in range(8)}, stop_at=2)
        with _patched(ch):
            out = operations.read_haldex_flash(device=None, start=0, length=8)
        self.assertTrue(out["bailed"])
        self.assertEqual(out["data"], bytes([0, 1]))        # kept the good bytes
        self.assertIn("0x2", out["reason"])
        # After the silent checksum at addr 2, the only remaining frame is the wake.
        self.assertEqual(_seq(ch.sent), [
            (BCAST, SLEEP), (HALDEX, START),
            (HALDEX, SET_ADDR), (HALDEX, CHECKSUM),     # addr 0
            (HALDEX, SET_ADDR), (HALDEX, CHECKSUM),     # addr 1
            (HALDEX, SET_ADDR), (HALDEX, CHECKSUM),     # addr 2 -> silent
            (BCAST, WAKE),
        ])

    def test_refused_bootloader_leaves_module_alone(self):
        ch = FakeHaldexBootloader({}, enter_bootloader=False)
        with _patched(ch):
            out = operations.read_haldex_flash(device=None, start=0, length=8)
        self.assertTrue(out["bailed"])
        self.assertEqual(out["read"], 0)
        # Sleep, the C0 retries, then wake -- never a set-address or checksum.
        cmds = [c for _t, c in _seq(ch.sent)]
        self.assertNotIn(SET_ADDR, cmds)
        self.assertNotIn(CHECKSUM, cmds)
        self.assertEqual(_seq(ch.sent)[0], (BCAST, SLEEP))
        self.assertEqual(_seq(ch.sent)[-1], (BCAST, WAKE))

    def test_stop_button_bails_and_still_wakes(self):
        ch = FakeHaldexBootloader({i: i for i in range(8)})
        calls = {"n": 0}

        def abort():
            calls["n"] += 1
            return calls["n"] > 2       # let two bytes through, then stop

        with _patched(ch):
            out = operations.read_haldex_flash(device=None, start=0, length=8, should_abort=abort)
        self.assertTrue(out["bailed"])
        self.assertEqual(out["data"], bytes([0, 1]))
        self.assertIn("request", out["reason"].lower())
        self.assertEqual(_seq(ch.sent)[-1], (BCAST, WAKE))   # always wakes


class SanityNote(unittest.TestCase):
    def test_flags_all_same_byte(self):
        ch = FakeHaldexBootloader({i: 0x55 for i in range(8)})
        with _patched(ch):
            out = operations.read_haldex_flash(device=None, start=0, length=8)
        self.assertIn("same", out["sanity"].lower())

    def test_recognises_c166_reset_vector(self):
        memory = {i: i & 0xFF for i in range(8)}
        memory[0] = 0xFA
        ch = FakeHaldexBootloader(memory)
        with _patched(ch):
            out = operations.read_haldex_flash(device=None, start=0, length=8)
        self.assertIn("0xFA", out["sanity"])


if __name__ == "__main__":
    unittest.main()
