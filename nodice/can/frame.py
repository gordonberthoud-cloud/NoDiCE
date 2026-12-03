"""A single CAN frame."""

from dataclasses import dataclass, field


@dataclass
class CanFrame:
    """One CAN bus frame: an identifier plus up to 8 data bytes.

    `extended` is True for 29-bit identifiers (what Volvo D2 uses) and False
    for 11-bit ones.
    """

    can_id: int
    data: bytes = b""
    extended: bool = True

    def __post_init__(self):
        if isinstance(self.data, (list, tuple, bytearray)):
            self.data = bytes(self.data)

    def hex(self):
        """Human-readable hex, e.g. '0xFFFFE  88 A6 F0 00 01'."""
        payload = " ".join(f"{b:02X}" for b in self.data)
        return f"0x{self.can_id:X}  {payload}".rstrip()
