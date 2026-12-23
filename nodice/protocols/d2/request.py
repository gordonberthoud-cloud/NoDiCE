"""D2 request/response — the canonical send-and-collect, ported from D2Request.

This mirrors the old tool's D2Request::process: it sends a D2 message's frames,
then reads response frames and strips the framing to return just the useful
payload bytes. Used for identity, logging, and any normal (non-bootloader)
request.

The byte-level rules are a faithful port; they are UNVERIFIED against a real
P1 car until we confirm with captures, so failures here are expected until we
debug on-car.
"""

from .framing import encode_request, D2_CAN_ID
from .errors import D2Error, check_d2_error


def process(channel, ecu_id, request_id, params=b"", timeout_ms=1000, send_delay_ms=0, trim=False):
    """Send a D2 request and return the response payload bytes.

    `channel` is a can.CanChannel. `request_id` is the service bytes (e.g.
    [0xA6, 0xF0, 0x00]); `params` are extra bytes. Raises D2Error on a negative
    response, or RuntimeError on send/receive failure.

    `trim=True` keeps only the valid bytes of each frame: the low nibble of
    the frame's first byte minus 8 (e.g. CB -> 3, 8F -> 7, 4E -> 6) says how
    many follow; the rest of the 8 bytes is padding. (In the middle frames of a
    long reply that nibble is a counter, and all 7 bytes count.) Needed where the reply
    length varies (the DTC list); left off elsewhere so reads/flashes behave
    exactly as before.
    """
    import time

    request_id = bytes(request_id)
    params = bytes(params)

    for frame in encode_request(ecu_id, request_id, params):
        channel.send(frame, timeout_ms)
        if send_delay_ms > 0:
            time.sleep(send_delay_ms / 1000.0)

    # One overall time limit, restarted only by a frame that belongs to our
    # answer. On a busy bus (the body bus, or a module that isn't there) other
    # modules' chatter arrives all the time; waiting "timeout per frame" and
    # skipping those frames meant the wait never ended (DTC page stuck on DEM).
    deadline = time.monotonic() + timeout_ms / 1000.0
    first = True
    in_series = False
    rest_request_size = len(request_id) - 1
    result = bytearray()

    while True:
        left_ms = int((deadline - time.monotonic()) * 1000)
        if left_ms <= 0:
            raise RuntimeError("Failed to receive D2 response (timeout)")
        resp = channel.receive_one(left_ms)
        if resp is None:
            raise RuntimeError("Failed to receive D2 response (timeout)")
        data = resp.data
        if not data:
            continue

        if first:
            check_d2_error(ecu_id, request_id, data)
            offset = 3
            if len(data) < offset + rest_request_size + 1:
                continue
            # Positive response: echoes ecu id and service id + 0x40.
            accept = (data[1] == ecu_id) and (data[2] == (request_id[0] + 0x40) & 0xFF)
            echoed = data[offset : offset + rest_request_size]
            if not accept or bytes(echoed) != request_id[1:]:
                continue
            in_series = not (data[0] & 0x40)
            first = False
            offset += rest_request_size
            deadline = time.monotonic() + timeout_ms / 1000.0
        elif in_series:
            offset = 1
            header = data[0]
            deadline = time.monotonic() + timeout_ms / 1000.0
            if header & 0x40:
                if header < 0x48:
                    raise D2Error("Wrong data length in series")
                in_series = False
        else:
            offset = 0

        if trim and data[0] & 0xC0:          # first or last frame; a middle one is always full
            valid = (data[0] & 0x0F) - 8
            end = 1 + valid if 0 <= valid <= 7 else len(data)
            result.extend(data[offset:max(offset, end)])
        else:
            result.extend(data[offset:])
        if not in_series:
            break

    return bytes(result)
