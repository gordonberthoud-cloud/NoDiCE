"""Aisin TF-80SC automatic gearbox control unit (TCM / "TCU", D2 module 0x6E).

Fitted to later P2 and some P80/P3 cars in place of the AW55-50/51. Read-only
helpers here; flashing it is not built.

The old VolvoTools read the TF-80SC one byte at a time with the D2 command
``B4 21 34`` followed by a 4-byte big-endian address and a length byte
(``D2Messages::createReadTCMTF80DataByAddr`` / ``D2ReaderTF80``). The AW55 uses
a different command (``A7`` + a 3-byte address); see ``tcu_aw55``. Address 0 of
the TF-80SC can't be read, so the old tool stored a 0 for it and began at 1.

NEVER TESTED with NoDiCE: nobody has read a TF-80SC through it.
"""

from .tcu_aw55 import TCM, UNTESTED  # same D2 module (0x6E), same "untested" note

__all__ = ["TCM", "UNTESTED", "READ_CMD", "ZERO_UNREADABLE", "read_request"]

# D2 service + sub-function the old tool used for a TF-80SC memory read.
READ_CMD = (0xB4, 0x21, 0x34)

# Address 0 can't be read from this TCU; the old tool returned 0 for it.
ZERO_UNREADABLE = True


def read_request(addr, size=1):
    """``(request_id, params)`` for ``d2.request.process``.

    Mirrors ``createReadTCMTF80DataByAddr``: the service bytes ``B4 21 34`` and
    then the address as four big-endian bytes plus the length. The old tool
    only ever asked for one byte at a time, so ``size`` defaults to 1.
    """
    if not 0 <= addr <= 0xFFFFFFFF:
        raise ValueError("TF-80SC address out of range")
    return list(READ_CMD), [
        (addr >> 24) & 0xFF,
        (addr >> 16) & 0xFF,
        (addr >> 8) & 0xFF,
        addr & 0xFF,
        size & 0xFF,
    ]
