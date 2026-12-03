"""Tests for VBF parsing, firmware loading, and D2 request/response.

Run on any OS (no adapter needed).
"""

import os
import sys
import struct

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nodice.formats.vbf import parse_vbf
from nodice.protocols.d2 import request
from nodice.can.frame import CanFrame


def test_vbf_parse_header_and_chunks():
    header = b"vbf_version = 2.5;\nheader {\n  sw_part_type = SBL;\n  call = 0x00400000;\n}\n"
    body = struct.pack(">I", 0x00400000) + struct.pack(">I", 4) + b"\xde\xad\xbe\xef" + b"\x00\x00"
    vbf = parse_vbf(header + body)
    assert vbf.call == 0x00400000
    assert len(vbf.chunks) == 1
    offset, data = vbf.chunks[0]
    assert offset == 0x00400000
    assert data == b"\xde\xad\xbe\xef"


class FakeChannel:
    """A CanChannel stand-in that replays queued response frames."""

    def __init__(self, responses):
        self.sent = []
        self._responses = list(responses)

    def send(self, frame, timeout_ms=200):
        self.sent.append(frame)

    def send_many(self, frames, timeout_ms=200):
        self.sent.extend(frames)

    def receive_one(self, timeout_ms=1000):
        return self._responses.pop(0) if self._responses else None

    def clear_rx(self):
        pass


def test_d2_request_single_frame_response():
    # requestMemory-style: ecu 0x7A, service [0xA6,0xF0,0x00], params [0x01]
    # response single frame (0x40 set): prefix, ecu, sid+0x40, echoed F0 00, payload
    resp = CanFrame(0xFFFFE, bytes([0xC0, 0x7A, 0xE6, 0xF0, 0x00, 0x11, 0x22]), extended=True)
    ch = FakeChannel([resp])
    out = request.process(ch, 0x7A, [0xA6, 0xF0, 0x00], [0x01])
    assert out == b"\x11\x22"
    assert ch.sent  # it sent the request


def test_d2_request_negative_response_raises():
    from nodice.protocols.d2.errors import D2Error
    # 0x7F negative response with code 0x31 (out of range)
    resp = CanFrame(0xFFFFE, bytes([0xC0, 0x7A, 0x7F, 0x31]), extended=True)
    ch = FakeChannel([resp])
    try:
        request.process(ch, 0x7A, [0xA6, 0xF0, 0x00], [0x01])
        assert False, "expected D2Error"
    except D2Error as exc:
        assert exc.code == 0x31


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
    print("All format/request tests passed.")
