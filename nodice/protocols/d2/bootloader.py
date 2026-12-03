"""D2 bootloader / flashing steps, ported from D2ProtocolCommonSteps.cpp.

These are the raw-frame commands the ECU bootloader understands. Unlike normal
D2 requests, each is a single 8-byte CAN frame of the form:

    [ecu_id, command, ...args...]   on CAN id 0xFFFFE

and the ECU answers with a frame whose data[1] is the response code.

This drives flashing and the full memory read. It is a faithful port of the
old tool's sequences, but it is UNVERIFIED on a real P1/ME9.0 car -- Gordon
reported reading/flashing were broken in the old tool for P1, so these are
exactly the sequences we expect to debug together on-car.

Everything that WRITES (erase, transfer) is only reached from the flasher,
which first takes a full backup and asks for confirmation.
"""

import time

from ...can.frame import CanFrame
from .framing import D2_CAN_ID


def _frame(ecu_id, data):
    payload = bytearray(8)
    payload[0] = ecu_id & 0xFF
    for i, b in enumerate(data[:7]):
        payload[1 + i] = b & 0xFF
    return CanFrame(D2_CAN_ID, bytes(payload), extended=True)


def _u32(value):
    return [(value >> 24) & 0xFF, (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF]


def write_and_check(channel, frame, to_check, count=10, timeout_ms=3000):
    """Send `frame`, then look for a reply whose data[1:] starts with to_check."""
    channel.send(frame, timeout_ms)
    to_check = list(to_check)
    for _ in range(count):
        resp = channel.receive_one(timeout_ms)
        if resp is None or len(resp.data) < 1 + len(to_check):
            continue
        if list(resp.data[1 : 1 + len(to_check)]) == to_check:
            return True
    return False


def write_and_check_any(channel, frame, to_checks, count=10, timeout_ms=3000):
    """Like write_and_check but succeeds if any of `to_checks` matches."""
    channel.send(frame, timeout_ms)
    for _ in range(count):
        resp = channel.receive_one(timeout_ms)
        if resp is None:
            continue
        for to_check in to_checks:
            to_check = list(to_check)
            if len(resp.data) >= 1 + len(to_check) and list(
                resp.data[1 : 1 + len(to_check)]
            ) == to_check:
                return True
    return False


def set_address(channel, ecu_id, offset):
    """Set the current memory address (0x9C). Ported from writeDataOffset...()."""
    frame = _frame(ecu_id, [0x9C] + _u32(offset))
    for _ in range(10):
        if write_and_check(channel, frame, [0x9C]):
            return
        time.sleep(1.0)
    raise RuntimeError("ECU did not acknowledge address set (0x9C)")


def checksum8(data, begin=0, end=None):
    """Port of calculateCheckSum(): fold a byte sum down to one byte."""
    if end is None:
        end = len(data)
    total = 0
    for i in range(begin, end):
        total += data[i]
    while True:
        total = ((total >> 24) & 0xFF) + ((total >> 16) & 0xFF) + ((total >> 8) & 0xFF) + (total & 0xFF)
        if ((total >> 8) & 0xFFFFFF) == 0:
            break
    return total & 0xFF


def fall_asleep(channel, seconds=2.0, interval_ms=5):
    """Put the bus to sleep by repeating 0xFF 0x86 (software periodic).

    The old tool used a hardware periodic message; we emulate it by resending
    at a short interval, which is functionally the same for this purpose.
    """
    frame = CanFrame(D2_CAN_ID, bytes([0xFF, 0x86, 0, 0, 0, 0, 0, 0]), extended=True)
    end = time.time() + seconds
    while time.time() < end:
        channel.send(frame, 100)
        time.sleep(interval_ms / 1000.0)


def wake_up(channel):
    """Wake the CAN network: send 0xFF 0xC8."""
    channel.send(CanFrame(D2_CAN_ID, bytes([0xFF, 0xC8, 0, 0, 0, 0, 0, 0]), extended=True), 200)


def start_pbl(channel, ecu_id):
    """Start the primary bootloader (0xC0 -> expect 0xC6)."""
    if not write_and_check(channel, _frame(ecu_id, [0xC0]), [0xC6]):
        raise RuntimeError("ECU did not enter primary bootloader (0xC0/0xC6)")


def start_routine(channel, ecu_id, addr):
    """Set address then run routine (0xA0 -> expect 0xA0)."""
    set_address(channel, ecu_id, addr)
    if not write_and_check(channel, _frame(ecu_id, [0xA0]), [0xA0]):
        raise RuntimeError("ECU did not start routine (0xA0)")


def _write_data_batches(ecu_id, data, begin, end, chunk=6, max_per_batch=10):
    batches = []
    i = begin
    while i < end:
        size = min(chunk, end - i)
        payload = bytearray(8)
        payload[0] = ecu_id & 0xFF
        payload[1] = (0xA8 + size) & 0xFF
        payload[2 : 2 + size] = bytes(data[i : i + size])
        if not batches or len(batches[-1]) >= max_per_batch:
            batches.append([])
        batches[-1].append(CanFrame(D2_CAN_ID, bytes(payload), extended=True))
        i += chunk
    return batches


def transfer_data(channel, ecu_id, chunks, progress_cb=None):
    """Write VBF/firmware chunks to the ECU and verify the checksum.

    `chunks` is a list of (write_offset, data_bytes). Port of transferData().
    """
    progress_cb = progress_cb or (lambda n: None)
    for write_offset, data in chunks:
        batches = _write_data_batches(ecu_id, data, 0, len(data))
        set_address(channel, ecu_id, write_offset)
        for batch in batches:
            channel.clear_rx()
            channel.send_many(batch, 50000)
            progress_cb(6 * len(batch))
        set_address(channel, ecu_id, write_offset)
        end_offset = write_offset + len(data)
        cs = checksum8(data, 0, len(data))
        frame = _frame(ecu_id, [0xB4] + _u32(end_offset))
        if not write_and_check(channel, frame, [0xB1, cs]):
            raise RuntimeError("Flash verify failed: checksums not equal")


def erase_flash(channel, ecu_id, chunks):
    """Erase the memory regions covered by `chunks`. Port of eraseFlash()."""
    for write_offset, data in chunks:
        set_address(channel, ecu_id, write_offset)
        time.sleep(1.0)
        if not write_and_check_any(
            channel, _frame(ecu_id, [0xF8]), [[0xF9, 0x00], [0xF9, 0x02]], count=30
        ):
            raise RuntimeError("Could not erase memory (0xF8/0xF9)")


def _send_read_one(channel, frame, timeout_ms=3000):
    channel.clear_rx()
    channel.send(frame, timeout_ms)
    resp = channel.receive_one(timeout_ms)
    if resp is None:
        raise RuntimeError("No response to read request")
    return resp


def read_memory_me7(channel, ecu_id, start, size, progress_cb=None, should_stop=None):
    """Read memory using the ME7 bootloader read command (0xBC).

    Port of D2ReaderME7: for each address, send [ecu, 0xBC, addr4] and append
    the returned bytes (response[2:]). Requires the SBL to be running first.
    """
    progress_cb = progress_cb or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    out = bytearray()
    for i in range(size):
        if should_stop():
            break
        addr = start + i
        resp = _send_read_one(channel, _frame(ecu_id, [0xBC] + _u32(addr)))
        for b in resp.data[2:]:
            out.append(b)
            progress_cb(1)
    return bytes(out)


def read_memory_checksum(channel, ecu_id, start, size, progress_cb=None, should_stop=None):
    """Read memory one byte at a time via the checksum trick (no SBL needed).

    Port of D2ReaderChecksum: set address, then [ecu, 0xB4, (addr+1)4]; when the
    reply is 0xB1 the byte is reply[2].
    """
    progress_cb = progress_cb or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    out = bytearray()
    for i in range(size):
        if should_stop():
            break
        addr = start + i
        set_address(channel, ecu_id, addr)
        resp = _send_read_one(channel, _frame(ecu_id, [0xB4] + _u32(addr + 1)))
        if len(resp.data) >= 3 and resp.data[1] == 0xB1:
            out.append(resp.data[2])
            progress_cb(1)
    return bytes(out)
