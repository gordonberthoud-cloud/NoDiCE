"""Error type for the J2534 layer."""

from .constants import STATUS_NOERROR

# J2534 v04.04 return codes -> names (from the standard's header).
ERROR_NAMES = {
    0x01: "ERR_NOT_SUPPORTED",
    0x02: "ERR_INVALID_CHANNEL_ID",
    0x03: "ERR_INVALID_PROTOCOL_ID",
    0x04: "ERR_NULL_PARAMETER",
    0x05: "ERR_INVALID_IOCTL_VALUE",
    0x06: "ERR_INVALID_FLAGS",
    0x07: "ERR_FAILED",
    0x08: "ERR_DEVICE_NOT_CONNECTED",
    0x09: "ERR_TIMEOUT",
    0x0A: "ERR_INVALID_MSG",
    0x0B: "ERR_INVALID_TIME_INTERVAL",
    0x0C: "ERR_EXCEEDED_LIMIT",
    0x0D: "ERR_INVALID_MSG_ID",
    0x0E: "ERR_DEVICE_IN_USE",
    0x0F: "ERR_INVALID_IOCTL_ID",
    0x10: "ERR_BUFFER_EMPTY",
    0x11: "ERR_BUFFER_FULL",
    0x12: "ERR_BUFFER_OVERFLOW",
    0x13: "ERR_PIN_INVALID",
    0x14: "ERR_CHANNEL_IN_USE",
    0x15: "ERR_MSG_PROTOCOL_ID",
    0x16: "ERR_INVALID_FILTER_ID",
    0x17: "ERR_NO_FLOW_CONTROL",
    0x18: "ERR_NOT_UNIQUE",
    0x19: "ERR_INVALID_BAUDRATE",
    0x1A: "ERR_INVALID_DEVICE_ID",
}

# Plain-English hints for the codes a user is most likely to hit.
ERROR_HINTS = {
    0x08: "the adapter isn't detected -- check its USB cable (and that it has power from the car/OBD port)",
    0x0E: "another program is using the adapter -- close other diagnostic apps and try again",
    0x1A: "the adapter isn't detected -- unplug and replug its USB cable",
    0x13: "the selected CAN pins aren't valid for this adapter -- try another CAN pins choice",
    0x19: "the adapter rejected the bus speed",
}


class J2534Error(Exception):
    """Raised when a J2534 driver call fails.

    Carries the numeric return code from the driver plus, when available, the
    text description the driver reports via PassThruGetLastError.
    """

    def __init__(self, message, code=None, detail=None):
        self.code = code
        self.detail = detail
        parts = [message]
        if code is not None:
            name = ERROR_NAMES.get(code)
            parts.append(f"(code 0x{code:02X}{' ' + name if name else ''})")
        if detail:
            parts.append(f"- driver says: {detail}")
        hint = ERROR_HINTS.get(code) if code is not None else None
        if hint:
            parts.append(f"-> {hint}")
        super().__init__(" ".join(parts))


def check(code, library, what):
    """Raise J2534Error unless `code` is STATUS_NOERROR."""
    if code != STATUS_NOERROR:
        detail = None
        try:
            detail = library.last_error()
        except Exception:
            pass
        raise J2534Error(f"{what} failed", code=code, detail=detail)
