"""Unit tests for the clean-room ISO-TP transport and UDS/KWP clients.

These exercise the framing and service logic against a scripted fake CAN
channel. No hardware, no car -- the platforms that use these are flagged
NEVER TESTED; this just proves the bytes are shaped correctly.
"""

from collections import deque

import pytest

from nodice.can.frame import CanFrame
from nodice.protocols.isotp import IsoTpLink, IsoTpError
from nodice.protocols import uds, kwp


class FakeChannel:
    """A CAN channel that records sent frames and replays a scripted rx queue.

    `responder(frame) -> list[CanFrame] | None` can push answers in reaction to
    each sent frame, which lets us model an ECU's flow control / replies.
    """

    def __init__(self, responder=None):
        self.sent = []
        self.rx = deque()
        self.responder = responder

    def send(self, frame, timeout_ms=200):
        self.sent.append(frame)
        if self.responder is not None:
            for reply in self.responder(frame) or []:
                self.rx.append(reply)

    def send_many(self, frames, timeout_ms=200):
        for f in frames:
            self.send(f, timeout_ms)

    def receive_one(self, timeout_ms=1000):
        return self.rx.popleft() if self.rx else None

    def receive(self, max_frames=16, timeout_ms=100):
        out = []
        while self.rx and len(out) < max_frames:
            out.append(self.rx.popleft())
        return out


def link(ch, **kw):
    return IsoTpLink(ch, tx_id=0x7E0, rx_id=0x7E8, extended=False, **kw)


# -- single frame ------------------------------------------------------------

def test_single_frame_send_pads_to_eight():
    ch = FakeChannel()
    link(ch).send(b"\x22\xF1\x90")
    assert len(ch.sent) == 1
    f = ch.sent[0]
    assert f.can_id == 0x7E0 and not f.extended
    assert f.data[0] == 0x03                 # SF, length 3
    assert f.data[1:4] == b"\x22\xF1\x90"
    assert len(f.data) == 8                  # padded


def test_single_frame_recv():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x03\x62\xF1\x90\x00\x00\x00\x00", extended=False))
    assert link(ch).recv() == b"\x62\xF1\x90"


def test_recv_ignores_other_ids():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x123, b"\x03\xDE\xAD\xBE", extended=False))
    ch.rx.append(CanFrame(0x7E8, b"\x02\x50\x03", extended=False))
    assert link(ch).recv() == b"\x50\x03"


# -- multi-frame send with flow control --------------------------------------

def test_multiframe_send_honours_flow_control():
    # On the First Frame, the "ECU" answers with a Flow Control CTS.
    def responder(frame):
        if (frame.data[0] >> 4) == 0x1:      # First Frame
            return [CanFrame(0x7E8, b"\x30\x00\x00\x00\x00\x00\x00\x00", extended=False)]
        return None

    ch = FakeChannel(responder)
    payload = bytes(range(20))               # 20 bytes -> FF + 2 CF
    link(ch).send(payload)
    frames = ch.sent
    assert (frames[0].data[0] >> 4) == 0x1
    assert frames[0].data[1] == 20
    assert frames[0].data[2:8] == payload[:6]
    assert (frames[1].data[0]) == 0x21       # CF seq 1
    assert frames[1].data[1:8] == payload[6:13]
    assert (frames[2].data[0]) == 0x22       # CF seq 2
    assert frames[2].data[1:8] == payload[13:20]


def test_multiframe_send_overflow_raises():
    def responder(frame):
        if (frame.data[0] >> 4) == 0x1:
            return [CanFrame(0x7E8, b"\x32\x00\x00", extended=False)]  # overflow
        return None

    ch = FakeChannel(responder)
    with pytest.raises(IsoTpError):
        link(ch).send(bytes(20))


# -- multi-frame receive ------------------------------------------------------

def test_multiframe_recv_sends_flow_control_and_reassembles():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x10\x14" + bytes(range(6)), extended=False))  # FF, len 20
    ch.rx.append(CanFrame(0x7E8, b"\x21" + bytes(range(6, 13)), extended=False))
    ch.rx.append(CanFrame(0x7E8, b"\x22" + bytes(range(13, 20)), extended=False))
    got = link(ch).recv()
    assert got == bytes(range(20))
    # We should have emitted a Flow Control CTS after the First Frame.
    assert any((f.data[0] >> 4) == 0x3 and (f.data[0] & 0x0F) == 0 for f in ch.sent)


# -- UDS client --------------------------------------------------------------

def test_uds_read_did():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x06\x62\xF1\x90\x41\x42\x43\x00", extended=False))
    client = uds.UdsClient(link(ch))
    assert client.read_did(uds.DID_VIN) == b"ABC"


def test_uds_negative_response_raises_named():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x03\x7F\x22\x31", extended=False))  # request out of range
    client = uds.UdsClient(link(ch))
    with pytest.raises(uds.UdsError) as exc:
        client.read_did(0x1234)
    assert exc.value.nrc == 0x31
    assert "out of range" in str(exc.value)


def test_uds_response_pending_then_answer():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x03\x7F\x19\x78", extended=False))  # pending
    ch.rx.append(CanFrame(0x7E8, b"\x07\x59\x02\xFF\x00\x00\x01\x0A", extended=False))
    client = uds.UdsClient(link(ch), timeout_ms=50)
    dtcs = client.read_dtcs()
    assert dtcs == [(0x000001, 0x0A)]


def test_uds_read_memory_builds_format_byte():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x03\x63\xAA\xBB\x00\x00\x00\x00", extended=False))
    client = uds.UdsClient(link(ch))
    client.read_memory_by_address(0x080000, 0x100, addr_bytes=3, size_bytes=2)
    req = ch.sent[0].data[1:]                  # drop the ISO-TP PCI byte
    assert req[0] == 0x23
    assert req[1] == 0x23                      # size=2 nibble, addr=3 nibble
    assert req[2:5] == (0x80000).to_bytes(3, "big")
    assert req[5:7] == (0x100).to_bytes(2, "big")


# -- KWP client --------------------------------------------------------------

def test_kwp_read_dtcs():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x05\x58\x01\x12\x34\x60", extended=False))
    client = kwp.KwpClient(link(ch))
    assert client.read_dtcs() == [(0x1234, 0x60)]


def test_kwp_negative_response():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x03\x7F\x27\x33", extended=False))  # security denied
    client = kwp.KwpClient(link(ch))
    with pytest.raises(kwp.KwpError) as exc:
        client.request_seed()
    assert exc.value.nrc == 0x33


# -- UDS programming sequence ------------------------------------------------

def test_uds_download_streams_blocks_and_exits():
    # Reply to each request. A First Frame (0x1n) carries the service at byte 2;
    # we queue the flow-control CTS and the eventual response together.
    def reply_for(sid):
        if sid == uds.REQUEST_DOWNLOAD:
            # 0x74, lengthFormatIdentifier 0x10 (1 length byte), maxBlock 0x06 -> 4 data
            return CanFrame(0x7E8, b"\x03\x74\x10\x06\x00\x00\x00\x00", extended=False)
        if sid == uds.TRANSFER_DATA:
            return CanFrame(0x7E8, b"\x02\x76\x01\x00\x00\x00\x00\x00", extended=False)
        if sid == uds.TRANSFER_EXIT:
            return CanFrame(0x7E8, b"\x01\x77\x00\x00\x00\x00\x00\x00", extended=False)
        return None

    def responder(frame):
        kind = frame.data[0] >> 4
        if kind == 0x1:                              # First Frame
            fc = CanFrame(0x7E8, b"\x30\x00\x00\x00\x00\x00\x00\x00", extended=False)
            r = reply_for(frame.data[2])
            return [fc, r] if r else [fc]
        if kind == 0x0:                              # Single Frame
            r = reply_for(frame.data[1])
            return [r] if r else None
        return None                                  # consecutive frames

    ch = FakeChannel(responder)
    client = uds.UdsClient(link(ch), timeout_ms=50)
    written = client.download(0x00080000, bytes(range(10)))   # 10 bytes, 4/block -> 3 blocks
    assert written == 10
    # Single-frame request: [PCI, 0x36, counter, data...] -> counter at index 2.
    counters = [f.data[2] for f in ch.sent if len(f.data) > 2 and f.data[1] == uds.TRANSFER_DATA]
    assert counters[:3] == [1, 2, 3]
    assert any(len(f.data) > 1 and f.data[1] == uds.TRANSFER_EXIT for f in ch.sent)


def test_uds_request_download_parses_max_block():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x04\x74\x20\x01\x00\x00\x00\x00", extended=False))
    client = uds.UdsClient(link(ch))
    assert client.request_download(0x1000, 0x40, addr_bytes=2, size_bytes=2) == 0x0100


def test_kwp_download_sequence():
    def reply_for(sid):
        if sid == kwp.REQUEST_DOWNLOAD:
            return CanFrame(0x7E8, b"\x02\x74\x80\x00\x00\x00\x00\x00", extended=False)
        if sid == kwp.TRANSFER_DATA:
            return CanFrame(0x7E8, b"\x01\x76\x00\x00\x00\x00\x00\x00", extended=False)
        if sid == kwp.REQUEST_TRANSFER_EXIT:
            return CanFrame(0x7E8, b"\x01\x77\x00\x00\x00\x00\x00\x00", extended=False)
        return None

    def responder(frame):
        kind = frame.data[0] >> 4
        if kind == 0x1:
            fc = CanFrame(0x7E8, b"\x30\x00\x00\x00\x00\x00\x00\x00", extended=False)
            r = reply_for(frame.data[2])
            return [fc, r] if r else [fc]
        if kind == 0x0:
            r = reply_for(frame.data[1])
            return [r] if r else None
        return None

    ch = FakeChannel(responder)
    client = kwp.KwpClient(link(ch), timeout_ms=50)
    assert client.download(0x8000, bytes(5), block=2) == 5
    assert any(len(f.data) > 1 and f.data[1] == kwp.REQUEST_TRANSFER_EXIT for f in ch.sent)


def test_uds_unlock_all_zero_seed_is_noop():
    ch = FakeChannel()
    ch.rx.append(CanFrame(0x7E8, b"\x06\x67\x01\x00\x00\x00\x00\x00", extended=False))  # zero seed
    client = uds.UdsClient(link(ch))
    assert client.unlock(lambda seed: b"\x00\x00\x00\x00") is None


def test_kwp_upload_sequence():
    """Request Upload (0x35) then Transfer Data (0x36) reads, until size is met.

    Each Transfer Data positive response carries two memory bytes; reading
    four bytes takes two reads, then Request Transfer Exit (0x37) closes it.
    This is the EDC17-over-TP2.0 read-out path (NEVER TESTED on a car)."""
    data_bytes = deque([b"\xAA\xBB", b"\xCC\xDD"])

    def reply_for(sid):
        if sid == kwp.REQUEST_UPLOAD:
            return CanFrame(0x7E8, b"\x02\x75\x02\x00\x00\x00\x00\x00", extended=False)
        if sid == kwp.TRANSFER_DATA:
            chunk = data_bytes.popleft() if data_bytes else b""
            body = bytes([0x76]) + chunk
            return CanFrame(0x7E8, bytes([len(body)]) + body + b"\x00" * (7 - len(body)),
                            extended=False)
        if sid == kwp.REQUEST_TRANSFER_EXIT:
            return CanFrame(0x7E8, b"\x01\x77\x00\x00\x00\x00\x00\x00", extended=False)
        return None

    def responder(frame):
        kind = frame.data[0] >> 4
        if kind == 0x1:                       # multi-frame first frame -> flow control
            fc = CanFrame(0x7E8, b"\x30\x00\x00\x00\x00\x00\x00\x00", extended=False)
            r = reply_for(frame.data[2])
            return [fc, r] if r else [fc]
        if kind == 0x0:                       # single frame
            r = reply_for(frame.data[1])
            return [r] if r else None
        return None

    ch = FakeChannel(responder)
    client = kwp.KwpClient(link(ch), timeout_ms=50)
    got = client.upload(0x000000, 4, block=2)
    assert got == b"\xAA\xBB\xCC\xDD"
    assert any(len(f.data) > 1 and f.data[1] == kwp.REQUEST_TRANSFER_EXIT for f in ch.sent)


def test_kwp_upload_stops_on_empty_payload():
    """If the ECU returns a Transfer Data response with no data, the read ends
    even if the requested size has not been reached."""
    def responder(frame):
        kind = frame.data[0] >> 4
        if kind == 0x1:
            fc = CanFrame(0x7E8, b"\x30\x00\x00\x00\x00\x00\x00\x00", extended=False)
            if frame.data[2] == kwp.REQUEST_UPLOAD:
                return [fc, CanFrame(0x7E8, b"\x02\x75\x08\x00\x00\x00\x00\x00", extended=False)]
            return [fc]
        if kind == 0x0:
            if frame.data[1] == kwp.TRANSFER_DATA:        # empty data -> no more
                return [CanFrame(0x7E8, b"\x01\x76\x00\x00\x00\x00\x00\x00", extended=False)]
            if frame.data[1] == kwp.REQUEST_TRANSFER_EXIT:
                return [CanFrame(0x7E8, b"\x01\x77\x00\x00\x00\x00\x00\x00", extended=False)]
        return None

    ch = FakeChannel(responder)
    client = kwp.KwpClient(link(ch), timeout_ms=50)
    assert client.upload(0x1000, 0x100, block=8) == b""


# -- UDS erase routine, matching the old VolvoTools eraseChunk ----------------

def test_uds_erase_sends_routine_ff00_addr_size():
    """UdsClient.erase must emit the old tool's exact erase routine:
    31 01 FF 00 <addr:4> <size:4>, and accept the 71 01 FF 00 .. reply."""
    def responder(frame):
        kind = frame.data[0] >> 4
        if kind == 0x1:                                  # First Frame of the 12-byte request
            fc = CanFrame(0x7E8, b"\x30\x00\x00\x00\x00\x00\x00\x00", extended=False)
            reply = CanFrame(0x7E8, b"\x05\x71\x01\xFF\x00\x00\x00\x00", extended=False)
            return [fc, reply]
        return None                                      # consecutive frames

    ch = FakeChannel(responder)
    resp = uds.UdsClient(link(ch), timeout_ms=50).erase(0x00080000, 0x00000100)
    # Reassemble the outgoing ISO-TP payload (First Frame + one Consecutive Frame).
    ff, cf = ch.sent[0].data, ch.sent[1].data
    payload = (bytes(ff[2:8]) + bytes(cf[1:7]))[:12]
    assert payload == bytes([0x31, 0x01, 0xFF, 0x00,
                             0x00, 0x08, 0x00, 0x00,     # address 0x00080000, big-endian
                             0x00, 0x00, 0x01, 0x00])    # size 0x100, big-endian
    assert resp[:2] == b"\x71\x01"       # positive response to routine control start


def test_uds_erase_routine_id_constant():
    assert uds.UdsClient.ERASE_ROUTINE == 0xFF00


def test_uds_read_memory_by_address_frames_like_the_tool():
    """UDS region read must use 0x23 ReadMemoryByAddress (as the old tool did),
    with a 4-byte address and 2-byte size (NoDiCE's corrected ALFID 0x24; the
    old tool's 0x44 + 1 size byte truncated a 0x100 block to 0)."""
    def responder(frame):
        kind = frame.data[0] >> 4
        if kind == 0x1:                                  # First Frame of the 8-byte request
            fc = CanFrame(0x7E8, b"\x30\x00\x00\x00\x00\x00\x00\x00", extended=False)
            reply = CanFrame(0x7E8, b"\x05\x63\xAA\xBB\xCC\xDD\x00\x00", extended=False)
            return [fc, reply]
        return None

    ch = FakeChannel(responder)
    data = uds.UdsClient(link(ch), timeout_ms=50).read_memory_by_address(
        0x00080000, 0x0004, addr_bytes=4, size_bytes=2)
    ff, cf = ch.sent[0].data, ch.sent[1].data
    payload = (bytes(ff[2:8]) + bytes(cf[1:7]))[:8]
    assert payload == bytes([0x23, 0x24, 0x00, 0x08, 0x00, 0x00, 0x00, 0x04])
    assert data == b"\xAA\xBB\xCC\xDD"
