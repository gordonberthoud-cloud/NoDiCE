"""The D2 protocol (Volvo P1/P2/P80).

D2 sends all traffic on one fixed 29-bit CAN identifier (0xFFFFE). A logical
D2 message is [ecu_id] + request_bytes + params, split across 8-byte CAN
frames with a one-byte prefix on each frame. This is ported faithfully from
the old VolvoTools code so we can run it against Gordon's car and compare.
"""

from .framing import D2_CAN_ID, encode_request, decode_response, D2Response
from . import messages

__all__ = [
    "D2_CAN_ID",
    "encode_request",
    "decode_response",
    "D2Response",
    "messages",
]
