"""Check whether the connected J2534 adapter can open the K-line bus.

The older P2/P80 engine ECUs (Bosch ME7) are reached over a K-line at 10400
baud, not CAN. Plenty of J2534 adapters are CAN-only, so a P2 K-line job on one
of those fails -- today only at connect time, with a raw driver error. This lets
NoDiCE check up front, like the wireless-adapter "Test connection" button does,
and tell the user plainly before they start a job.

What the check proves, and what it doesn't: opening the channel proves the
adapter (its driver/firmware) ADVERTISES the K-line protocol. It does not prove
the physical K-line pin is wired and level-shifted correctly end to end. But it
reliably catches the common failure -- a CAN-only adapter that cannot do K-line
at all -- which is exactly what Gordon asked about.

Read-only: it opens each K-line channel and closes it straight away, sending
nothing to the car.
"""

from . import j2534
from .j2534 import constants as c

KLINE_BAUD = 10400

# The P2/P80 ME7 K-line speaks KWP2000 (ISO14230); ISO9141 is the plain K-line
# variant. An adapter that can open either one can drive the K-line, so we report
# both and treat "any opened" as capable.
PROTOCOLS = (
    ("ISO14230 (KWP2000)", c.ISO14230),
    ("ISO9141", c.ISO9141),
)


def probe(lib):
    """Try to open each K-line protocol at 10400 baud on an already-open J2534
    library. Returns {protocol_name: True if it opened, else the error string}.
    Each channel is closed again immediately; nothing is sent to the car."""
    out = {}
    for name, pid in PROTOCOLS:
        try:
            chan = lib.connect(pid, 0, KLINE_BAUD)
        except Exception as exc:  # noqa: BLE001 - any driver/connect failure = not supported
            out[name] = str(exc)
            continue
        out[name] = True
        try:
            chan.disconnect()
        except Exception:  # noqa: BLE001 - closing a just-opened probe channel
            pass
    return out


def capable(result):
    """True if the adapter opened at least one K-line protocol."""
    return any(v is True for v in result.values())


def describe(result):
    """A one-paragraph, plain-language summary of a probe result."""
    opened = [name for name, v in result.items() if v is True]
    if opened:
        return (
            "This adapter can open the K-line (" + ", ".join(opened) + "), so it can reach "
            "the older P2/P80 engine ECUs that use it. Note: opening the bus doesn't prove the "
            "K-line pin is wired correctly all the way to the ECU -- but a CAN-only adapter "
            "would have failed this check."
        )
    why = "; ".join(f"{name}: {v}" for name, v in result.items())
    return (
        "This adapter could not open a K-line channel at 10400 baud, so it can't reach the "
        "P2/P80 engine ECUs that need it. You'd need a J2534 adapter with K-line (ISO9141 / "
        "ISO14230) support for those cars. (" + why + ")"
    )


def test(device):
    """Open the adapter named by `device` and probe its K-line capability.
    Returns (result_dict, summary_string). Read-only."""
    lib = j2534.shared.acquire(device.function_library)
    try:
        result = probe(lib)
    finally:
        j2534.shared.release(lib)
    return result, describe(result)
