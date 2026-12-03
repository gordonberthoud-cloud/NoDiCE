"""D2 frame building and response reassembly.

Ported from the old tool's `generateCanFrames` (D2Message.cpp). A logical D2
message is the bytes:

    [ecu_id] + request_id + params

split into 8-byte CAN frames. Each frame's first byte is a prefix that marks
whether the frame is the first and/or last of the message and how many data
bytes it carries:

    prefix = 0x08
           + 0x80  if this is the FIRST frame
           + 0x40  if this is the LAST frame (otherwise a 0..7 sequence number)
           + N     the data-byte count, only on the first and last frames

The remaining up-to-7 bytes are message data, zero-padded to 8 bytes total.

The response side uses the same prefix convention. The reassembler below is a
faithful mirror of it, but it is marked UNVERIFIED: the plan is to capture
real responses from Gordon's car first and confirm the reassembly matches
before we trust decoded values.
"""

from dataclasses import dataclass

from ...can.frame import CanFrame

# D2 uses one fixed 29-bit identifier for everything.
D2_CAN_ID = 0xFFFFE

_MAX_PAYLOAD_PER_FRAME = 7


def encode_request(ecu_id: int, request_id, params=b""):
    """Build the CAN frames for one D2 request.

    This is a direct port of generateCanFrames(): same prefix maths, same
    byte order, same zero padding to 8 bytes.
    """
    request_id = bytes(request_id)
    params = bytes(params)
    logical = bytes([ecu_id]) + request_id + params
    data_size = len(logical)

    frames = []
    series_counter = 0
    i = 0
    while i < data_size:
        payload_size = min(data_size - i, _MAX_PAYLOAD_PER_FRAME)
        first = i == 0
        last = (i + payload_size) >= data_size

        prefix = 0x08
        prefix += 0x80 if first else 0
        prefix += 0x40 if last else series_counter
        prefix += payload_size if (first or last) else 0

        frame_bytes = bytearray(8)
        frame_bytes[0] = prefix & 0xFF
        for j in range(payload_size):
            frame_bytes[1 + j] = logical[i + j]

        frames.append(CanFrame(D2_CAN_ID, bytes(frame_bytes), extended=True))
        series_counter = (series_counter + 1) % 8
        i += _MAX_PAYLOAD_PER_FRAME

    return frames


@dataclass
class D2Response:
    """A reassembled D2 response.

    `ecu_id` is the first logical byte (the ECU that answered). `data` is
    everything after it (the service id echo + payload).
    """

    ecu_id: int
    data: bytes
    frames: list  # the raw CanFrames that made it up (for debugging)

    def hex(self):
        payload = " ".join(f"{b:02X}" for b in self.data)
        return f"ecu=0x{self.ecu_id:02X}  {payload}".rstrip()


def decode_response(frames):
    """Reassemble D2 response frames into messages.

    Accepts a list of CanFrame (only those on D2_CAN_ID are considered) and
    returns a list of D2Response. Frames that don't form a complete message
    (no last-frame marker yet) are left out of the result.

    UNVERIFIED against a real car -- confirm with captured logs first.
    """
    responses = []
    current_logical = bytearray()
    current_frames = []
    collecting = False

    for frame in frames:
        if frame.can_id != D2_CAN_ID or not frame.data:
            continue
        prefix = frame.data[0]
        first = bool(prefix & 0x80)
        last = bool(prefix & 0x40)

        if first:
            current_logical = bytearray()
            current_frames = []
            collecting = True

        if not collecting:
            # A stray continuation/last frame with no start -- skip it.
            continue

        if first or last:
            # On first/last frames the prefix is 0x08 + size, so the data-byte
            # count is the low nibble minus the 0x08 base.
            n = (prefix & 0x0F) - 0x08
        else:
            n = _MAX_PAYLOAD_PER_FRAME
        n = max(0, min(n, len(frame.data) - 1))

        current_logical.extend(frame.data[1 : 1 + n])
        current_frames.append(frame)

        if last:
            if current_logical:
                responses.append(
                    D2Response(
                        ecu_id=current_logical[0],
                        data=bytes(current_logical[1:]),
                        frames=list(current_frames),
                    )
                )
            collecting = False
            current_logical = bytearray()
            current_frames = []

    return responses
