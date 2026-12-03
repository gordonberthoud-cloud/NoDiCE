"""D2 protocol errors, ported from D2Error.cpp."""

_MESSAGES = {
    0x10: "Generic Error",
    0x11: "Service not supported",
    0x12: "Sub Function not supported or invalid message format",
    0x21: "Busy - repeat request",
    0x22: "Conditions not correct",
    0x23: "Request action not yet completed",
    0x31: "Request out of range",
    0x33: "Security access denied",
    0x63: "Abnormal stop",
    0x80: "Access level too low",
    0x81: "Busy bus",
    0x82: "DTC(-s) had been stored again",
    0x83: "Memory not erased",
    0x84: "Abnormal stop",
    0x85: "Request action not yet completed",
    0x86: "Request action not yet completed",
}


class D2Error(Exception):
    """A negative/erroneous D2 response."""

    def __init__(self, message, code=None):
        self.code = code
        if code is not None:
            message = f"{message} (0x{code:02X})"
        super().__init__(message)


def check_d2_error(ecu_id, request_id, data):
    """Raise D2Error if the response frame indicates a negative response.

    A D2 negative response echoes the ECU id and reports a service id of
    0x7F-style rejection; we treat a mismatch where byte[2] == 0x7F (or the
    error marker) with an error code as a failure. This is a light port; the
    exact negative-response shape is one of the things to confirm on-car.
    """
    if len(data) >= 3 and data[1] == ecu_id and data[2] == 0x7F:
        code = data[3] if len(data) > 3 else None
        raise D2Error(_MESSAGES.get(code, "D2 negative response"), code=code)
