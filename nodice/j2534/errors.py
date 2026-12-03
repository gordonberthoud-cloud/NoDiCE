"""Error type for the J2534 layer."""

from .constants import STATUS_NOERROR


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
            parts.append(f"(code 0x{code:02X})")
        if detail:
            parts.append(f"- {detail}")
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
