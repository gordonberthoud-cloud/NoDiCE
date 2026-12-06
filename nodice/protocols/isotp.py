"""ISO 15765-2 (ISO-TP) transport over CAN.

This is the segmenting layer that UDS (ISO 14229) and KWP2000-on-CAN
(ISO 14230) ride on. It is a clean-room implementation of the published
standard -- single/first/consecutive frames and flow control -- not a port of
the old VolvoTools code (which had no UDS/KWP stack of its own worth copying).

A message up to 7 bytes goes in one Single Frame. Longer messages send a First
Frame, wait for the receiver's Flow Control, then stream Consecutive Frames
honouring the block size and separation time the receiver asked for.

Nothing here has been tried on a real car. The platforms that use it are all
flagged NEVER TESTED in the UI.
"""

import time

from ..can.frame import CanFrame

# PCI (protocol control information) frame types -- the high nibble of byte 0.
SF = 0x0   # Single Frame
FF = 0x1   # First Frame
CF = 0x2   # Consecutive Frame
FC = 0x3   # Flow Control

# Flow-control status (low nibble of a FC frame's byte 0).
FC_CTS = 0x0    # clear to send
FC_WAIT = 0x1   # wait, another FC is coming
FC_OVFLW = 0x2  # overflow / abort


class IsoTpError(Exception):
    """A transport-level failure: timeout, overflow, or a malformed sequence."""


class IsoTpLink:
    """One ISO-TP conversation: a channel, the request id we send on, and the
    response id we listen for.

    `channel` is a can.CanChannel. `tx_id`/`rx_id` are the CAN identifiers.
    `extended` picks 29-bit (True, Volvo/Ford) or 11-bit (False) addressing.
    `padding` is the byte unused tail bytes are filled with (ISO-TP frames are
    always 8 bytes on classic CAN); None leaves frames short.
    """

    def __init__(self, channel, tx_id, rx_id, extended=True, padding=0x00,
                 st_min_ms=0, block_size=0, timeout_ms=1000):
        self.channel = channel
        self.tx_id = tx_id
        self.rx_id = rx_id
        self.extended = extended
        self.padding = padding
        self.st_min_ms = st_min_ms      # our ask when WE receive
        self.block_size = block_size    # our ask when WE receive (0 = all at once)
        self.timeout_ms = timeout_ms

    # -- helpers --------------------------------------------------------------
    def _frame(self, payload):
        data = bytes(payload)
        if self.padding is not None and len(data) < 8:
            data = data + bytes([self.padding]) * (8 - len(data))
        return CanFrame(can_id=self.tx_id, data=data, extended=self.extended)

    def _rx(self, timeout_ms):
        """Next frame addressed to us (rx_id), or None on timeout."""
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            remaining = max(1, int((deadline - time.monotonic()) * 1000))
            frame = self.channel.receive_one(remaining)
            if frame is None:
                return None
            if frame.can_id == self.rx_id:
                return frame
            if time.monotonic() >= deadline:
                return None

    @staticmethod
    def _st_to_seconds(st):
        if st <= 0x7F:
            return st / 1000.0          # 0..127 ms
        if 0xF1 <= st <= 0xF9:
            return (st - 0xF0) / 10000.0  # 100..900 us
        return 0.0

    # -- send -----------------------------------------------------------------
    def send(self, data, timeout_ms=None):
        """Send one ISO-TP message (a full service request)."""
        timeout_ms = timeout_ms or self.timeout_ms
        data = bytes(data)
        if len(data) <= 7:
            self.channel.send(self._frame([(SF << 4) | len(data), *data]), timeout_ms)
            return

        # First Frame: 12-bit length, first 6 payload bytes.
        n = len(data)
        head = [(FF << 4) | ((n >> 8) & 0x0F), n & 0xFF, *data[:6]]
        self.channel.send(self._frame(head), timeout_ms)
        idx = 6
        seq = 1

        while idx < n:
            bs, st = self._await_fc(timeout_ms)
            sent_in_block = 0
            while idx < n:
                chunk = data[idx:idx + 7]
                self.channel.send(self._frame([(CF << 4) | (seq & 0x0F), *chunk]), timeout_ms)
                idx += len(chunk)
                seq = (seq + 1) & 0x0F
                sent_in_block += 1
                if idx < n:
                    delay = self._st_to_seconds(st)
                    if delay:
                        time.sleep(delay)
                if bs and sent_in_block >= bs:
                    break   # wait for the next Flow Control

    def _await_fc(self, timeout_ms):
        """Wait for a Flow Control frame; return (block_size, st_min). Honours
        WAIT frames by looping, raises on overflow or timeout."""
        while True:
            frame = self._rx(timeout_ms)
            if frame is None or len(frame.data) < 3:
                raise IsoTpError("No flow control from the ECU (transport timeout)")
            b0 = frame.data[0]
            if (b0 >> 4) != FC:
                raise IsoTpError(f"Expected flow control, got frame type {b0 >> 4}")
            status = b0 & 0x0F
            if status == FC_OVFLW:
                raise IsoTpError("ECU reported buffer overflow")
            if status == FC_WAIT:
                continue
            return frame.data[1], frame.data[2]   # block size, STmin

    # -- receive --------------------------------------------------------------
    def recv(self, timeout_ms=None):
        """Receive one full ISO-TP message and return its bytes."""
        timeout_ms = timeout_ms or self.timeout_ms
        frame = self._rx(timeout_ms)
        if frame is None:
            raise IsoTpError("No response from the ECU (transport timeout)")
        b0 = frame.data[0]
        kind = b0 >> 4

        if kind == SF:
            length = b0 & 0x0F
            return bytes(frame.data[1:1 + length])

        if kind == FF:
            length = ((b0 & 0x0F) << 8) | frame.data[1]
            out = bytearray(frame.data[2:8])
            # Tell the sender to stream the rest.
            self.channel.send(self._frame(
                [(FC << 4) | FC_CTS, self.block_size & 0xFF, self.st_min_ms & 0xFF]), timeout_ms)
            expect_seq = 1
            while len(out) < length:
                cf = self._rx(timeout_ms)
                if cf is None:
                    raise IsoTpError("Response cut off (transport timeout mid-message)")
                if (cf.data[0] >> 4) != CF:
                    raise IsoTpError("Expected a consecutive frame")
                if (cf.data[0] & 0x0F) != (expect_seq & 0x0F):
                    raise IsoTpError("Consecutive frames out of order")
                out.extend(cf.data[1:])
                expect_seq = (expect_seq + 1) & 0x0F
            return bytes(out[:length])

        raise IsoTpError(f"Unexpected ISO-TP frame type {kind}")

    def request(self, data, timeout_ms=None):
        """Send a request and return the full response message."""
        self.send(data, timeout_ms)
        return self.recv(timeout_ms)
