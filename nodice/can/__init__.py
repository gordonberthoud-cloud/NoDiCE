"""CAN layer: a simple frame type and an abstract channel.

Protocols talk to a `CanChannel` (send/receive `CanFrame`s) and do not care
whether the frames actually travel over a J2534 adapter or, one day, some
other transport. This mirrors the `ICanChannel` idea from the old tool.
"""

from .frame import CanFrame
from .channel import CanChannel, J2534CanChannel

__all__ = ["CanFrame", "CanChannel", "J2534CanChannel"]
