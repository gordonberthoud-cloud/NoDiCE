"""Tests for D2 framing. These run on any OS (no adapter needed)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nodice.protocols.d2 import encode_request, decode_response
from nodice.protocols.d2 import messages
from nodice.can.frame import CanFrame


def test_single_frame_request_memory():
    # requestMemory: ECM_ME(0x7A), [0xA6,0xF0,0x00], params [0x01]
    # logical = 7A A6 F0 00 01  -> 5 bytes, single frame.
    # prefix = 0x08 + 0x80(first) + 0x40(last) + 5(size) = 0xCD
    frames = encode_request(messages.ECU.ECM_ME, [0xA6, 0xF0, 0x00], [0x01])
    assert len(frames) == 1
    f = frames[0]
    assert f.can_id == 0xFFFFE
    assert f.extended is True
    assert list(f.data) == [0xCD, 0x7A, 0xA6, 0xF0, 0x00, 0x01, 0x00, 0x00]


def test_vin_request_is_single_frame():
    # CEM(0x50), [0xB9,0xFB] -> logical 50 B9 FB = 3 bytes
    # prefix = 0x08+0x80+0x40+3 = 0xCB
    frames = messages.request_vin()
    assert len(frames) == 1
    assert list(frames[0].data) == [0xCB, 0x50, 0xB9, 0xFB, 0x00, 0x00, 0x00, 0x00]


def test_multi_frame_split():
    # 20-byte logical message spans multiple frames.
    # ecu(1) + request(0) + params(19) = 20 bytes -> frames of 7,7,6.
    frames = encode_request(0x7A, [], bytes(range(1, 20)))
    assert len(frames) == 3
    # first frame: prefix 0x08+0x80+7 = 0x8F
    assert frames[0].data[0] == 0x8F
    # middle frame: 0x08 + series_counter(1) = 0x09, no size nibble
    assert frames[1].data[0] == 0x09
    # last frame: 0x08+0x40+ size. remaining = 20-14 = 6 -> 0x4E
    assert frames[2].data[0] == 0x4E


def test_encode_then_decode_roundtrip():
    # A response that uses the same framing should reassemble to the payload.
    ecu = 0x7A
    request = [0xB4, 21, 34]
    params = [0x00, 0x08, 0x00, 0x00, 0x10]
    frames = encode_request(ecu, request, params)
    responses = decode_response(frames)
    assert len(responses) == 1
    assert responses[0].ecu_id == ecu
    assert list(responses[0].data) == request + params


def test_decode_ignores_non_d2_ids():
    noise = [CanFrame(0x123, b"\x11\x22", extended=False)]
    assert decode_response(noise) == []


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
    print("All D2 framing tests passed.")
