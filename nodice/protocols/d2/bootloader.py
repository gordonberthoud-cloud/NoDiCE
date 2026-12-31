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


def _replies(channel, count, timeout_ms):
    """Yield up to `count` frames, but never wait longer than `timeout_ms` in total.

    The old tool waited up to 3 s for *each* of 10 frames, so a silent bus
    cost 30 s per try (and set_address tried 10 times = 5 minutes). An ECU
    answers in milliseconds, so one 3 s window per try is plenty.
    """
    deadline = time.monotonic() + timeout_ms / 1000.0
    for _ in range(count):
        left_ms = int((deadline - time.monotonic()) * 1000)
        if left_ms <= 0:
            return
        resp = channel.receive_one(left_ms)
        if resp is not None:
            yield resp


def write_and_check(channel, frame, to_check, count=10, timeout_ms=3000):
    """Send `frame`, then look for a reply whose data[1:] starts with to_check."""
    return write_and_check_any(channel, frame, [to_check], count, timeout_ms)


def write_and_check_any(channel, frame, to_checks, count=10, timeout_ms=3000):
    """Like write_and_check but succeeds if any of `to_checks` matches."""
    channel.send(frame, timeout_ms)
    checks = [list(t) for t in to_checks]
    for resp in _replies(channel, count, timeout_ms):
        for to_check in checks:
            if len(resp.data) >= 1 + len(to_check) and list(
                resp.data[1 : 1 + len(to_check)]
            ) == to_check:
                return True
    return False


SET_ADDRESS_TRIES = 5


def set_address(channel, ecu_id, offset, on_retry=None):
    """Set the current memory address (0x9C). Ported from writeDataOffset...()."""
    frame = _frame(ecu_id, [0x9C] + _u32(offset))
    for attempt in range(1, SET_ADDRESS_TRIES + 1):
        if write_and_check(channel, frame, [0x9C]):
            return
        if on_retry:
            on_retry(f"No answer to 'set address 0x{offset:X}' (try {attempt}/{SET_ADDRESS_TRIES})")
        if attempt < SET_ADDRESS_TRIES:
            time.sleep(1.0)
    raise RuntimeError(
        f"ECU didn't accept memory address 0x{offset:X} (command 0x9C) after "
        f"{SET_ADDRESS_TRIES} tries")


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


def fall_asleep(channels, seconds=2.0, interval_ms=5):
    """Put the bus(es) to sleep by repeating 0xFF 0x86 (software periodic).

    `channels` is one CanChannel or a list (P1: HS + MS, like the old tool).
    The old tool used a hardware periodic message; we emulate it by resending
    at a short interval, which is functionally the same for this purpose.
    """
    channels = channels if isinstance(channels, (list, tuple)) else [channels]
    frame = CanFrame(D2_CAN_ID, bytes([0xFF, 0x86, 0, 0, 0, 0, 0, 0]), extended=True)
    end = time.time() + seconds
    while time.time() < end:
        for ch in channels:
            ch.send(frame, 100)
        time.sleep(interval_ms / 1000.0)


def wake_up(channels):
    """Wake the CAN network: send 0xFF 0xC8 on every bus given."""
    channels = channels if isinstance(channels, (list, tuple)) else [channels]
    for ch in channels:
        ch.send(CanFrame(D2_CAN_ID, bytes([0xFF, 0xC8, 0, 0, 0, 0, 0, 0]), extended=True), 200)


CATCH_GAP_S = 0.004        # between two sleep messages
CATCH_ASK_S = 0.1          # between two "are you in your bootloader?"
CATCH_BODY_S = 0.25        # between two sleep messages on the body bus
CATCH_WINDOW_MS = 20       # how long the ME9 listens after power-up (worked out from its code, not measured)


def catch_at_power_up(can, others, ecu_id, seconds, on_status=None, should_stop=None):
    """Catch a P1 ME9 in its bootloader while its power comes on.

    After a real loss of power the ECU listens for the sleep message (FF 86)
    for about 20 ms BEFORE it starts its software. One message in that time
    and it stays in the bootloader. So keep sending it, and keep asking the
    bootloader (C0) whether it's there. True = caught, None = stopped,
    False = time's up.

    With the ECU off there may be nobody on the bus to confirm a message, so
    failed sends are normal here. `others` (the body bus) is put to sleep right
    after the engine bus, and kept asleep: switching the ignition on wakes it.
    Those repeats don't wait (timeout 0), so they don't hold up the engine bus.
    """
    on_status = on_status or (lambda m: None)
    should_stop = should_stop or (lambda: False)
    sleep = CanFrame(D2_CAN_ID, bytes([0xFF, 0x86, 0, 0, 0, 0, 0, 0]), extended=True)
    end = time.monotonic() + seconds
    ask_at = 0.0

    def body(timeout_ms):
        for ch in others:
            try:
                ch.send(sleep, timeout_ms)
            except Exception:
                pass                        # no body bus, as on the bench

    for _ in range(5):                      # the engine bus first: the body bus never sleeps alone
        try:
            can.send(sleep, 20)
        except Exception:
            pass
    for _ in range(3):
        body(100)
    body_at = time.monotonic() + CATCH_BODY_S
    last_ok, gaps, told = None, [], False
    while time.monotonic() < end:
        if should_stop():
            return None
        try:
            can.send(sleep, 20)
            now = time.monotonic()
            if last_ok is not None:
                gaps.append(now - last_ok)
            last_ok = now
        except Exception:
            last_ok = None
        now = time.monotonic()
        there = False
        try:
            if now >= ask_at:
                ask_at = now + CATCH_ASK_S
                can.send(_frame(ecu_id, [0xC0]), 20)
            there = any(bytes(f.data[:2]) == bytes([ecu_id, 0xC6]) for f in can.receive(16, 0))
        except Exception:
            pass
        if there:
            for _ in range(3):
                body(100)
            return True
        if now >= body_at:
            body_at = now + CATCH_BODY_S
            body(0)
        if not told and len(gaps) >= 200:
            told = True
            usual = sorted(gaps)[len(gaps) * 9 // 10] * 1000
            if usual > CATCH_WINDOW_MS * 0.75:
                on_status(f"This adapter needs about {usual:.0f} ms per message, and the ECU only listens for about "
                          f"{CATCH_WINDOW_MS} ms. It may take several tries, or a faster adapter.")
        time.sleep(CATCH_GAP_S)
    return False


PBL_TRIES = 3


def start_pbl(channel, ecu_id, on_retry=None, tries=PBL_TRIES):
    """Start the primary bootloader (0xC0 -> expect 0xC6), asking up to 3 times."""
    for attempt in range(1, tries + 1):
        if write_and_check(channel, _frame(ecu_id, [0xC0]), [0xC6]):
            return
        if attempt < tries:
            if on_retry:
                on_retry(f"No answer from ECU 0x{ecu_id:02X} to 'enter bootloader' (try {attempt}/{tries}), "
                         "asking again...")
            time.sleep(1.0)
    raise RuntimeError(
        f"ECU 0x{ecu_id:02X} didn't enter its bootloader (0xC0, no 0xC6 answer after {tries} tries). "
        "Check the ignition is ON (engine off), then try again. If it keeps happening, turn the "
        "ignition off for 30 seconds and back on.")


def start_routine(channel, ecu_id, addr, on_retry=None):
    """Set address then run routine (0xA0 -> expect 0xA0)."""
    set_address(channel, ecu_id, addr, on_retry)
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


def transfer_data(channel, ecu_id, chunks, progress_cb=None, on_retry=None):
    """Write VBF/firmware chunks to the ECU and verify the checksum.

    `chunks` is a list of (write_offset, data_bytes). Port of transferData().
    """
    progress_cb = progress_cb or (lambda n: None)
    for write_offset, data in chunks:
        batches = _write_data_batches(ecu_id, data, 0, len(data))
        set_address(channel, ecu_id, write_offset, on_retry)
        for batch in batches:
            channel.clear_rx()
            channel.send_many(batch, 50000)
            progress_cb(6 * len(batch))
        set_address(channel, ecu_id, write_offset, on_retry)
        end_offset = write_offset + len(data)
        cs = checksum8(data, 0, len(data))
        frame = _frame(ecu_id, [0xB4] + _u32(end_offset))
        if not write_and_check(channel, frame, [0xB1, cs]):
            raise RuntimeError("Flash verify failed: checksums not equal")


def erase_flash(channel, ecu_id, chunks, timeout_s=120):
    """Erase the memory regions covered by `chunks` (one F8 per block start).

    Like the old eraseFlash(), but F9 02 is a refusal, not a success (the old
    tool accepted either).
    """
    for write_offset, data in chunks:
        set_address(channel, ecu_id, write_offset)
        time.sleep(1.0)
        channel.clear_rx()
        channel.send(_frame(ecu_id, [0xF8]), 3000)
        deadline = time.monotonic() + timeout_s
        while True:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Erase at 0x{write_offset:X} didn't finish (no F9 00 from the ECU)")
            resp = channel.receive_one(1000)
            if resp is None or len(resp.data) < 3 or resp.data[0] != ecu_id or resp.data[1] != 0xF9:
                continue
            if resp.data[2] == 0x02:
                raise RuntimeError(
                    f"The bootloader refused to erase at 0x{write_offset:X} (it answered F9 02). "
                    "Nothing was erased there.")
            if resp.data[2] == 0x00:
                break


# ---------------------------------------------------------------------------
# P1 ME9.0 SBL flashing (from its disassembly -- see platforms/p1.py)
#
#   erase  0xF8 : only at address 0x20000 (erases 0x20000-0x8FFFF and
#                 0xA0000-0x1FFFFF) or 0x1E0000 (0x1E0000-0x1EFFFF).
#                 Replies F9 01 "erasing", then F9 00 "done";
#                 F9 02 means REFUSED (wrong address).
#   write  0xA8+n: n data bytes (1-6) at the current address; only after a
#                 successful erase, else A9 02. While its buffer is full it
#                 sends A9 01 (wait) and later A9 00 (go on).
#   verify 0xB4 : checksum of [address, end) -> B1 <sum>.
# ---------------------------------------------------------------------------

ME9_ERASE_ALL = 0x20000


ME9_REFUSED = ("Nothing was erased or written, so the ECU is as it was. The stock P1 ME9.0 "
               "bootloader only erases at 0x020000 or 0x1E0000.")


def erase_me9(channel, ecu_id, address=ME9_ERASE_ALL, timeout_s=600, quiet_s=60, on_status=None,
              refused=ME9_REFUSED):
    """Erase with the ME9.0 SBL and wait for it to finish (can take minutes).

    The SBL sends F9 01 when it starts and again for every sector, so a long
    silence (``quiet_s``) means it stopped; ``timeout_s`` caps the whole erase.
    It never reports a failed erase (F9 00 comes anyway), which is why every
    write is verified by checksum afterwards.
    """
    on_status = on_status or (lambda m: None)
    set_address(channel, ecu_id, address, on_status)
    channel.clear_rx()
    channel.send(_frame(ecu_id, [0xF8]), 3000)
    hard_deadline = time.monotonic() + timeout_s
    deadline = min(hard_deadline, time.monotonic() + quiet_s)
    started = False
    while time.monotonic() < deadline:
        resp = channel.receive_one(1000)
        if resp is None or len(resp.data) < 3 or resp.data[0] != ecu_id or resp.data[1] != 0xF9:
            continue
        code = resp.data[2]
        if code == 0x02:
            raise RuntimeError(
                f"The bootloader refused to erase at 0x{address:X} (it answered F9 02). " + refused)
        if code == 0x01:
            deadline = min(hard_deadline, time.monotonic() + quiet_s)
            if not started:
                started = True
                on_status("Erasing flash -- this can take a minute or two...")
        if code == 0x00:
            return
    raise RuntimeError("Erase didn't finish in time (no F9 00 from the ECU)")


def _drain_flow(channel, ecu_id, wait_s=5.0):
    """Look at what the SBL said since the last batch; pause while it's busy."""
    busy_until = None
    while True:
        # Not busy: just look at what's already buffered (timeout 0 returns at once).
        timeout = 0 if busy_until is None else max(1, int((busy_until - time.monotonic()) * 1000))
        resp = channel.receive_one(timeout)
        if resp is None:
            if busy_until is None or time.monotonic() >= busy_until:
                return
            continue
        d = resp.data
        if len(d) < 3 or d[0] != ecu_id or d[1] != 0xA9:
            continue
        if d[2] == 0x02:
            raise RuntimeError("The bootloader refused to write (A9 02: flash not erased)")
        if d[2] == 0x01:
            busy_until = time.monotonic() + wait_s
        elif d[2] == 0x00 and busy_until is not None:
            return


ME9_VERIFY_STEP = 0x10000  # verify in 64 KB pieces: one 8-bit sum per piece, not per region


def verify_me9(channel, ecu_id, write_offset, data, on_status=None, timeout_ms=20000, step=ME9_VERIFY_STEP):
    """Ask the SBL for the checksum (B4) of each piece of what was just written.

    The SBL never reports a failed erase or write, so this is the only proof
    the flash took. It's only an 8-bit sum, so we check many small pieces
    instead of one big region. Never skip it.
    """
    for pos in range(0, len(data), step):
        piece = data[pos:pos + step]
        start = write_offset + pos
        end = start + len(piece)
        set_address(channel, ecu_id, start, on_status)
        cs = checksum8(piece, 0, len(piece))
        if not write_and_check(channel, _frame(ecu_id, [0xB4] + _u32(end)), [0xB1, cs],
                               count=50, timeout_ms=timeout_ms):
            raise RuntimeError(
                f"Verify failed for 0x{start:X}-0x{end - 1:X}: the flash doesn't match the file")


# The ECU's last "software valid" marker. With this word, the first one and the
# start of the program right, it starts the software without checking anything else.
ME9_MARKER_2 = 0x1EFFFC


def unmark_me9(channel, ecu_id):
    """Make the ECU stay in its bootloader: erase the 0x1E0000 block, which holds
    marker 2. Volvo's loader zeroes the marker before that erase. Raises if the
    marker is still there afterwards."""
    erase_me9(channel, ecu_id, address=0x1E0000, timeout_s=60, quiet_s=15)
    set_address(channel, ecu_id, ME9_MARKER_2)
    if not write_and_check_any(channel, _frame(ecu_id, [0xB4] + _u32(ME9_MARKER_2 + 4)),
                               [[0xB1, 0xFF], [0xB1, 0x00]]):
        raise RuntimeError("the marker is still there")


FLASH_AGAIN = "Keep the power on and flash again straight away."


def write_me9(channel, ecu_id, chunks, progress_cb=None, on_status=None, verify_timeout_ms=20000,
              pause_point=None):
    """Write and verify (see _write_me9). If that fails, make sure the ECU can't
    start the damaged software, and say what to do.

    The markers are written with everything else, before the last checksums are
    checked. So a flash that fails late could already look complete to the ECU:
    then marker 2 is taken away again.
    """
    sent = [False]                     # has marker 2 gone out?
    try:
        _write_me9(channel, ecu_id, chunks, progress_cb, on_status, verify_timeout_ms, pause_point, sent)
    except Exception as exc:
        safe = True
        if sent[0]:
            if on_status:
                on_status("The flash failed near the end. Marking the software as unfinished, so the ECU "
                          "won't try to start it...")
            try:
                unmark_me9(channel, ecu_id)
            except Exception:
                safe = False
        if safe and "flash again" in str(exc):          # it already says what to do
            raise
        if safe:
            tail = f"The ECU waits in its bootloader and won't start until a flash finishes. {FLASH_AGAIN}"
        else:
            tail = (f"NoDiCE couldn't mark the software as unfinished, so the ECU may try to start it. {FLASH_AGAIN} "
                    "If the ECU doesn't answer then, use Flasher > Wait for power-up.")
        raise RuntimeError(f"{str(exc).rstrip('.')}. {tail}") from exc


def _write_me9(channel, ecu_id, chunks, progress_cb, on_status, verify_timeout_ms, pause_point, sent):
    """Write erased flash with the ME9.0 SBL, honour its busy signal, verify each chunk.

    Whole 1 KB pieces that are blank (0xFF) in the file are skipped: the
    erase already left them 0xFF, and the verify still checks them.

    `pause_point()` runs between batches, after the SBL has finished the
    previous one; it may block (user pressed Pause). The SBL has no idle
    timeout -- its main loop just waits and feeds its watchdog -- and each
    A8 frame carries its own bytes for the next address, so carrying on
    later is the same as carrying on now.
    """
    progress_cb = progress_cb or (lambda n: None)
    for write_offset, data in chunks:
        written = 0
        for lo, hi in nonblank_segments(write_offset, data):
            skipped = lo - written
            if skipped:
                progress_cb(skipped)      # already 0xFF after the erase
            set_address(channel, ecu_id, write_offset + lo, on_status)
            channel.clear_rx()
            for batch in _write_data_batches(ecu_id, data, lo, hi):
                at = write_offset + lo + sum(f.data[1] - 0xA8 for f in batch)
                sent[0] = sent[0] or at > ME9_MARKER_2
                channel.send_many(batch, 50000)
                lo = at - write_offset
                _drain_flow(channel, ecu_id)
                progress_cb(sum(f.data[1] - 0xA8 for f in batch))
                if pause_point is not None:
                    pause_point()
            written = hi
        if len(data) > written:
            progress_cb(len(data) - written)
        # Verify the WHOLE region, skipped parts included: they must read 0xFF.
        verify_me9(channel, ecu_id, write_offset, data, on_status, verify_timeout_ms)


def write_checked(channel, ecu_id, chunk, progress_cb=None, on_status=None, pause_point=None,
                  verify_timeout_ms=20000):
    """Write one erased piece with a loader that works like the ME9.0 one (busy
    signal, B4 checksum), and verify it. Nothing here knows about P1 markers."""
    _write_me9(channel, ecu_id, [chunk], progress_cb, on_status, verify_timeout_ms, pause_point, [False])


SKIP_BLANK = True
BLANK_PIECE = 0x400    # skip only whole, aligned 1 KB pieces that are all 0xFF


def nonblank_segments(write_offset, data, piece=BLANK_PIECE):
    """[(lo, hi)] offsets into `data` that need writing.

    Erased flash already reads 0xFF, so whole 1 KB pieces (aligned to the
    flash address) that are all 0xFF in the file don't need sending. Pieces
    are word-aligned, so every segment starts and ends on a whole 4-byte
    flash word. Each segment is started with its own 0x9C, the same way a
    second region is.
    """
    if not SKIP_BLANK:
        return [(0, len(data))] if data else []
    out = []
    first_edge = (-write_offset) % piece            # first aligned boundary inside data
    edges = [0] + list(range(first_edge or piece, len(data), piece)) + [len(data)]
    edges = sorted(set(e for e in edges if 0 <= e <= len(data)))
    for a, b in zip(edges, edges[1:]):
        blank = (b - a == piece) and data[a:b] == b"\xFF" * piece
        if blank:
            continue
        if out and out[-1][1] == a:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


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
        try:
            resp = _send_read_one(channel, _frame(ecu_id, [0xBC] + _u32(addr)))
        except RuntimeError:
            # One quiet retry, then give up with the address in the message.
            try:
                resp = _send_read_one(channel, _frame(ecu_id, [0xBC] + _u32(addr)))
            except RuntimeError:
                raise RuntimeError(f"ECU stopped answering while reading at 0x{addr:X}") from None
        for b in resp.data[2:]:
            out.append(b)
            progress_cb(1)
    return bytes(out)


def _checksum_byte(channel, ecu_id, addr, timeout_ms=3000):
    """Ask for the checksum of [addr, addr+1) -- i.e. the byte at addr.

    Returns the byte, or None if no 0xB1 answer came within the window.
    Other frames that turn up (e.g. a late 0x9C echo) are skipped.
    """
    channel.clear_rx()
    channel.send(_frame(ecu_id, [0xB4] + _u32(addr + 1)), timeout_ms)
    for resp in _replies(channel, 10, timeout_ms):
        if len(resp.data) >= 3 and resp.data[0] == ecu_id and resp.data[1] == 0xB1:
            return resp.data[2]
    return None


def sbl_sum_add(total, byte):
    """One step of the ME9 SBL's B4 checksum: 8-bit add with end-around carry.

    From the decoded handler (0x7F906C): s += b; if s > 0xFF: s = (s & 0xFF) + 1.
    """
    total += byte
    if total > 0xFF:
        total = (total & 0xFF) + 1
    return total


def sbl_sum(data):
    total = 0
    for b in data:
        total = sbl_sum_add(total, b)
    return total


def byte_from_sums(before, after):
    """The byte that turned running sum `before` into `after`, or None when it
    could be either 0x00 or 0xFF (the only case the sum can't tell apart)."""
    d = after - before
    if d > 0:
        return d
    if d < 0:
        return d + 0xFF
    return 0 if before == 0 else None


FAST_BLOCK = 0x1000     # each block is checked against one whole-block B4 from the ECU
FAST_WINDOW = 0x100     # re-anchor (0x9C) at least this often, so each B4 sums few bytes


def _wait_b1(channel, ecu_id, timeout_ms=1000):
    for resp in _replies(channel, 20, timeout_ms):
        if len(resp.data) >= 3 and resp.data[0] == ecu_id and resp.data[1] == 0xB1:
            return resp.data[2]
    return None


# Read requests are queued without waiting for the adapter to confirm they
# went out (J2534 WriteMsgs timeout 0): that confirmation is an extra USB
# round trip per byte. The answer (or its absence) is what we check anyway.
READ_SEND_TIMEOUT_MS = 0


def _b4(channel, ecu_id, end, timeout_ms=1000):
    """Running sum from the current anchor up to `end` (exclusive)."""
    channel.send(_frame(ecu_id, [0xB4] + _u32(end)), READ_SEND_TIMEOUT_MS)
    return _wait_b1(channel, ecu_id, timeout_ms)


def _exact_byte(channel, ecu_id, addr, timeout_ms=1000):
    """Anchor at addr and sum one byte, sent together in one go.

    The 0x9C echo may never arrive: the SBL has a single transmit buffer and
    the B1 answer can replace the echo before it goes out. Only B1 matters.
    """
    channel.send_many([_frame(ecu_id, [0x9C] + _u32(addr)),
                       _frame(ecu_id, [0xB4] + _u32(addr + 1))], READ_SEND_TIMEOUT_MS)
    return _wait_b1(channel, ecu_id, timeout_ms)


def _fast_block(channel, ecu_id, lo, hi):
    """Read [lo, hi) with running sums; None if the ECU stopped answering."""
    out = bytearray()
    anchor, total = None, 0
    addr = lo
    while addr < hi:
        need_anchor = (anchor is None or addr - anchor >= FAST_WINDOW
                       or (out and out[-1] == 0xFF and total != 0))
        if not need_anchor:
            after = _b4(channel, ecu_id, addr + 1)
            if after is None:
                return None
            b = byte_from_sums(total, after)
            if b is not None:
                out.append(b)
                total = after
                addr += 1
                continue
        b = _exact_byte(channel, ecu_id, addr)
        if b is None:
            return None
        out.append(b)
        anchor, total = addr, b
        addr += 1
    return bytes(out)


def _block_sum(channel, ecu_id, lo, hi):
    set_address(channel, ecu_id, lo)
    return _b4(channel, ecu_id, hi, timeout_ms=3000)


def read_memory_fast(channel, ecu_id, start, size, progress_cb=None, should_stop=None,
                     on_retry=None):
    """Faster ME9 SBL read: running sums instead of one 0x9C + 0xB4 per byte.

    The B4 command sums from the anchor set by 0x9C up to the end it's given,
    and leaves the anchor where it is. So one anchor and a B4 per byte gives a
    running sum, and each byte is the difference of two sums: one request per
    byte instead of two. The sum can't tell 0x00 from 0xFF in a run, so those
    bytes (and every byte after an 0xFF) are read exactly, anchoring and
    summing in one go.

    Every 4 KB block is then checked against one B4 over the whole block. A
    block that doesn't match, or where the ECU stops answering, is read again
    with the old one-byte method.
    """
    progress_cb = progress_cb or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    out = bytearray()
    addr, end = start, start + size
    channel.clear_rx()
    while addr < end:
        if should_stop():
            break
        hi = min(addr + FAST_BLOCK, end)
        data = _fast_block(channel, ecu_id, addr, hi)
        ok = data is not None and _block_sum(channel, ecu_id, addr, hi) == sbl_sum(data)
        if not ok:
            if on_retry:
                on_retry(f"Block 0x{addr:X}-0x{hi - 1:X} didn't check out; reading it again the slow way")
            channel.clear_rx()
            data = read_memory_checksum(channel, ecu_id, addr, hi - addr, None, None, on_retry)
            channel.clear_rx()
        out += data
        progress_cb(len(data))
        addr = hi
    return bytes(out)


def read_memory_checksum(channel, ecu_id, start, size, progress_cb=None, should_stop=None,
                         on_retry=None):
    """Read memory one byte at a time via the checksum trick.

    Port of D2ReaderChecksum: set address (0x9C), then [ecu, 0xB4, (addr+1)4];
    the 0xB1 reply's data[2] is the byte. This is also the only way to read
    with the P1 ME9.0 SBL (it has no 0xBC read command).
    """
    progress_cb = progress_cb or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    out = bytearray()
    for i in range(size):
        if should_stop():
            break
        addr = start + i
        value = None
        for _attempt in range(3):
            set_address(channel, ecu_id, addr, on_retry)
            value = _checksum_byte(channel, ecu_id, addr)
            if value is not None:
                break
            if on_retry:
                on_retry(f"No checksum answer at 0x{addr:X}, trying again")
        if value is None:
            raise RuntimeError(f"ECU stopped answering while reading at 0x{addr:X} (0xB4)")
        out.append(value)
        progress_cb(1)
    return bytes(out)
