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


class J2534CanChannel(CanChannel):
    """A CanChannel backed by a connected J2534 channel."""

    def __init__(self, j2534_channel):
        self._ch = j2534_channel

    def send(self, frame: CanFrame, timeout_ms: int = 200) -> None:
        self._ch.write(
            frame.can_id, frame.data, extended=frame.extended, timeout=timeout_ms
        )

    def receive(self, max_frames: int = 16, timeout_ms: int = 100):
        raw = self._ch.read(max_msgs=max_frames, timeout=timeout_ms)
        frames = []
        for can_id, payload in raw:
            frames.append(CanFrame(can_id=can_id, data=payload, extended=True))
        return frames
