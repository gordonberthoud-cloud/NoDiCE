"""VAG Transport Protocol 2.0 (TP2.0) over CAN.

VW/Audi group cars don't use ISO-TP; they set up a dynamic "channel" to a
module and stream KWP2000 data over it. This implements the documented TP2.0
handshake -- channel setup, parameter exchange, and the data framing with its
own sequence/ack/flow bytes -- so the KWP client can run on top of it for the
VAG platform.

Clean-room from public TP2.0 documentation; never run on a car. VAG is flagged
NEVER TESTED in the UI.
"""

import time

from ..can.frame import CanFrame
from .isotp import IsoTpError

# Channel-setup opcodes (byte 1 of a setup frame).
SETUP_REQUEST = 0xC0
SETUP_RESPONSE_OK = 0xD0
# Channel-parameter opcodes.
PARAM_REQUEST = 0xA0
PARAM_RESPONSE = 0xA1

# Data-frame op nibble (high nibble of byte 0).
OP_WAIT_ACK_MORE = 0x1    # more frames follow, ack expected
OP_WAIT_ACK_LAST = 0x2    # last frame of a block... (kept for clarity)
OP_NO_ACK_MORE = 0x3
OP_LAST = 0x1             # last-packet flag is the 0x10 bit


class Tp20Link:
    """A TP2.0 channel to one module, exposing send()/recv() of KWP payloads.

    `channel` is a can.CanChannel. `dest` is the logical module id (e.g. 0x01
    engine, 0x02 gearbox). Addressing is 11-bit on VAG.
    """

    SETUP_BROADCAST = 0x200

    def __init__(self, channel, dest=0x01, timeout_ms=1000):
        self.channel = channel
        self.dest = dest
        self.timeout_ms = timeout_ms
        self.tx_id = None       # where we send channel data (from setup response)
        self.rx_id = None       # where the module sends to us
        self.seq_tx = 0
        self.seq_rx = 0
        self.block_size = 0x0F
        self.st_min = 0

    def _rx(self, can_id, timeout_ms):
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            frame = self.channel.receive_one(
                max(1, int((deadline - time.monotonic()) * 1000)))
            if frame is not None and frame.can_id == can_id:
                return frame
        return None

    def open(self):
        """Run the channel-setup and parameter handshake."""
        setup = [self.dest, SETUP_REQUEST, 0x00, 0x10, 0x00, 0x03, 0x01]
        self.channel.send(CanFrame(can_id=self.SETUP_BROADCAST, data=setup, extended=False),
                          self.timeout_ms)
        resp = self._rx(0x200 + self.dest, self.timeout_ms)
        if resp is None or len(resp.data) < 7 or resp.data[1] != SETUP_RESPONSE_OK:
            raise IsoTpError("TP2.0 channel setup refused / no answer")
        # Bytes 2..3 = CAN id the module listens on (little-endian, with a valid flag).
        self.tx_id = resp.data[2] | (resp.data[3] << 8)
        self.rx_id = resp.data[4] | (resp.data[5] << 8)

        # Channel parameters: ask, read the module's timing back.
        self.channel.send(CanFrame(can_id=self.tx_id,
                                   data=[PARAM_REQUEST, 0x0F, 0x8A, 0xFF, 0x32, 0xFF],
                                   extended=False), self.timeout_ms)
        par = self._rx(self.rx_id, self.timeout_ms)
        if par is None or par.data[0] != PARAM_RESPONSE:
            raise IsoTpError("TP2.0 parameter exchange failed")
        self.block_size = par.data[1]
        return self

    def send(self, data, timeout_ms=None):
        """Send one KWP payload as TP2.0 data frames (6 payload bytes/frame)."""
        timeout_ms = timeout_ms or self.timeout_ms
        data = bytes(data)
        # Length prefix (2 bytes, big-endian) precedes the KWP payload.
        body = bytes([(len(data) >> 8) & 0xFF, len(data) & 0xFF]) + data
        chunks = [body[i:i + 6] for i in range(0, len(body), 6)] or [b""]
        for i, chunk in enumerate(chunks):
            last = (i == len(chunks) - 1)
            op = 0x10 if last else 0x20     # 0x1n last/ack, 0x2n more/ack
            head = op | (self.seq_tx & 0x0F)
            self.channel.send(CanFrame(can_id=self.tx_id, data=[head, *chunk],
                                       extended=False), timeout_ms)
            self.seq_tx = (self.seq_tx + 1) & 0x0F
            if not last:
                time.sleep(self.st_min / 1000.0)

    def recv(self, timeout_ms=None):
        """Receive one KWP payload from the module's data frames."""
        timeout_ms = timeout_ms or self.timeout_ms
        out = bytearray()
        length = None
        while True:
            frame = self._rx(self.rx_id, timeout_ms)
            if frame is None:
                raise IsoTpError("No TP2.0 data from the module (timeout)")
            head = frame.data[0]
            out.extend(frame.data[1:])
            if length is None and len(out) >= 2:
                length = (out[0] << 8) | out[1]
            last = (head & 0xF0) in (0x10,)
            if last and length is not None and len(out) >= 2 + length:
                return bytes(out[2:2 + length])
            if last:
                return bytes(out[2:]) if length is not None else bytes(out)
