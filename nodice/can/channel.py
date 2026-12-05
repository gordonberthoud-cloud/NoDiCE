"""Abstract CAN channel + the J2534-backed implementation.

`CanChannel` is the interface protocols use. `J2534CanChannel` wraps a
`j2534.J2534Channel` so the bytes actually go out over the adapter. The
conversion between a `CanFrame` and the adapter's raw (id, payload) pairs is
the same mapping the old tool did in J2534ChannelAdapter.cpp.
"""

from abc import ABC, abstractmethod

from .frame import CanFrame


class CanChannel(ABC):
    """Send and receive CAN frames, transport-agnostic."""

    @abstractmethod
    def send(self, frame: CanFrame, timeout_ms: int = 200) -> None: ...

    @abstractmethod
    def receive(self, max_frames: int = 16, timeout_ms: int = 100):
        """Return a list of CanFrame (possibly empty)."""

    def send_many(self, frames, timeout_ms: int = 200):
        for frame in frames:
            self.send(frame, timeout_ms)

    def receive_one(self, timeout_ms: int = 1000):
        """Return the next single CanFrame, or None if none arrived in time."""
        frames = self.receive(max_frames=1, timeout_ms=timeout_ms)
        return frames[0] if frames else None

    def clear_rx(self):
        """Discard any buffered incoming frames. Default: best-effort no-op."""
        pass

    def clear_tx(self):
        """Discard any frames still queued to send. Default: best-effort no-op."""
        pass


class J2534CanChannel(CanChannel):
    """A CanChannel backed by a connected J2534 channel."""

    def __init__(self, j2534_channel):
        self._ch = j2534_channel

    def send(self, frame: CanFrame, timeout_ms: int = 200) -> None:
        self._ch.write(
            frame.can_id, frame.data, extended=frame.extended, timeout=timeout_ms
        )

    def send_many(self, frames, timeout_ms: int = 200):
        """All frames in one adapter call (the old tool's batch send)."""
        self._ch.write_many([(f.can_id, f.data, f.extended) for f in frames], timeout=timeout_ms)

    def receive(self, max_frames: int = 16, timeout_ms: int = 100):
        raw = self._ch.read(max_msgs=max_frames, timeout=timeout_ms)
        frames = []
        for can_id, payload in raw:
            frames.append(CanFrame(can_id=can_id, data=payload, extended=True))
        return frames

    def receive_timed(self, max_frames: int = 64, timeout_ms: int = 100):
        """Like receive(), but returns (can_id, timestamp_us) pairs using the
        adapter's own microsecond RX timestamps. Used by the timing probe."""
        return [(cid, ts) for cid, _payload, ts
                in self._ch.read_timed(max_msgs=max_frames, timeout=timeout_ms)]

    def clear_rx(self):
        self._ch.clear_rx_buffer()

    def clear_tx(self):
        self._ch.clear_tx_buffer()
