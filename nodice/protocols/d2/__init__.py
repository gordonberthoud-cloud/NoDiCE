"""The D2 protocol (Volvo P1/P2/P80).

D2 sends all traffic on one fixed 29-bit CAN identifier (0xFFFFE). A logical
D2 message is [ecu_id] + request_bytes + params, split across 8-byte CAN
frames with a one-byte prefix on each frame. This is ported faithfully from
the old VolvoTools code so we can run it against Gordon's car and compare.

Submodules:
  framing     -> build request frames / reassemble responses
  request     -> send-and-collect a normal request (identity, logging)
  bootloader  -> raw bootloader commands (flash, erase, memory read)
  messages    -> catalog of ready-made requests
  errors      -> D2 negative-response handling
"""

from .framing import D2_CAN_ID, encode_request, decode_response, D2Response
from .errors import D2Error
from . import messages
from . import request
from . import bootloader

__all__ = [
    "D2_CAN_ID",
    "encode_request",
    "decode_response",
    "D2Response",
    "D2Error",
    "messages",
    "request",
    "bootloader",
]
