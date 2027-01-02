"""Subaru Denso SH7058 over CAN: SSM diagnostics + the flash-kernel protocol.

These are the 2008+ 32-bit Denso ECUs (Impreza/WRX/STI, Forester, Legacy) that
talk ISO 15765 (ISO-TP) over CAN at 500 kbit/s, tester id 0x7E0, ECU reply
0x7E8. NoDiCE's 2013 WRX support rides on this.

Two things live here:

* `SsmClient` -- SSM ("Subaru Select Monitor") requests the STOCK ECU answers,
  with no kernel: identity (ECU ID / CAL ID / VIN / CVN) and the "read
  addresses" command (0xA8) used for live logging. This is all NoDiCE needs
  for logging and identify, and it needs nothing loaded into the ECU.

* `KernelClient` -- the commands a reflashing kernel (loaded into the ECU's
  RAM) answers: ID, CRC-32, read area, flash enable/write. NoDiCE does not
  bundle such a kernel yet (see nodice/platforms/subaru.py), so this is the
  PC-side plumbing, exercised only against the simulated ECU in the tests.

Everything here is a clean-room implementation from the published SSM protocol
and the open-source FastECU/npkern *protocol* (wire bytes and the seed/key
algorithm, which are facts, not code): no code was copied. NEVER TESTED on a
real car; the platform is gated off until it has been.
"""

import time

from .isotp import IsoTpLink, IsoTpError

# CAN ids (ISO 15765-4, 11-bit). The Subaru engine ECU answers here.
REQ_ID = 0x7E0
RESP_ID = 0x7E8
BAUD = 500000

# SSM service bytes.
SSM_ECUID = 0xAA        # reply 0xEA + 5-byte ECU id
SSM_READ_ADDR = 0xA8    # 0xA8 0x00 then N x 3-byte item; reply 0xE8 + one byte each
SSM_READ_REPLY = 0xE8
SSM_ECUID_REPLY = 0xEA

# OBD-II mode 09 identifiers the ECU also answers (used for CAL ID / VIN / CVN).
OBD_INFO = 0x09
OBD_INFO_REPLY = 0x49


class SubaruError(RuntimeError):
    """An SSM / kernel request the ECU refused or didn't answer."""


class SsmClient:
    """SSM over ISO-TP against the stock Subaru ECU. Read-only requests only.

    `channel` is a can.CanChannel. Requests go out on 0x7E0 and replies come
    back on 0x7E8, both 11-bit.
    """

    def __init__(self, channel, tx_id=REQ_ID, rx_id=RESP_ID, timeout_ms=1500):
        self.link = IsoTpLink(channel, tx_id, rx_id, extended=False, padding=0x00,
                              timeout_ms=timeout_ms)
        self.timeout_ms = timeout_ms

    def _request(self, payload, expect, timeout_ms=None):
        try:
            self.link.send(payload, timeout_ms or self.timeout_ms)
            reply = self.link.recv(timeout_ms or self.timeout_ms)
        except IsoTpError as exc:
            raise SubaruError(f"no answer from the ECU ({exc})") from exc
        if not reply:
            raise SubaruError("empty reply from the ECU")
        if reply[0] != expect:
            raise SubaruError(f"unexpected reply 0x{reply[0]:02X} (wanted 0x{expect:02X})")
        return reply

    # -- identity ------------------------------------------------------------

    def ecu_id(self):
        """The 5-byte ECU id (hex string), from SSM 0xAA."""
        reply = self._request([SSM_ECUID], SSM_ECUID_REPLY)
        # 0xEA then three response-control bytes then the 5 id bytes.
        ident = bytes(reply[4:9])
        if len(ident) < 5:
            raise SubaruError("the ECU id reply was too short")
        return ident[:5].hex().upper()

    def _mode09(self, pid):
        reply = self._request([OBD_INFO, pid], OBD_INFO_REPLY)
        if len(reply) < 3 or reply[1] != pid:
            raise SubaruError(f"no mode 09 data for PID 0x{pid:02X}")
        # 0x49 pid count, then the item(s).
        return bytes(reply[3:])

    def cal_id(self):
        """The calibration id (e.g. 'AE5L600L'), from OBD-II mode 09 PID 04."""
        data = self._mode09(0x04)
        text = "".join(chr(b) for b in data if 0x20 <= b < 0x7F).strip()
        return text or None

    def vin(self):
        """The VIN, from OBD-II mode 09 PID 02."""
        data = self._mode09(0x02)
        text = "".join(chr(b) for b in data if 0x20 <= b < 0x7F).strip()
        return text or None

    def cvn(self):
        """Calibration verification number (hex), from OBD-II mode 09 PID 06."""
        return self._mode09(0x06).hex().upper() or None

    # -- logging -------------------------------------------------------------

    def read_addresses(self, items):
        """SSM "read addresses": ask for one byte at each 3-byte item and
        return the bytes in the same order.

        `items` is a list of 24-bit integers. On the 2011+ 32-bit CAN ECUs a
        standard channel's item is a logger id (0..847); an extended channel's
        item is a real RAM address (which needs the read-addresses patch in
        the flashed software). Either way the ECU returns one byte per item.
        """
        if not items:
            return b""
        payload = bytearray([SSM_READ_ADDR, 0x00])
        for it in items:
            payload += bytes([(it >> 16) & 0xFF, (it >> 8) & 0xFF, it & 0xFF])
        reply = self._request(payload, SSM_READ_REPLY)
        data = bytes(reply[1:])       # 0xE8 then one byte per item
        if len(data) < len(items):
            raise SubaruError(f"the ECU returned {len(data)} of {len(items)} requested bytes")
        return data[:len(items)]


# ---------------------------------------------------------------------------
# Reflashing kernel (loaded into ECU RAM). PC side only; NoDiCE bundles no
# kernel yet, so this runs only against the simulated ECU in the tests.
# ---------------------------------------------------------------------------

KERNEL_START_ADDR = 0xFFFF3000     # where the kernel is uploaded and run
KERNEL_COMM = 0xBEEF               # command word every kernel frame carries

# Kernel sub-commands (npkern-style; facts from the open protocol).
K_ID = 0x01
K_CRC = 0x02
K_READ_AREA = 0x03
K_PROG_VOLT = 0x04
K_MAX_MSG = 0x05
K_MAX_BLK = 0x06
K_FLASH_ENABLE = 0x20
K_FLASH_DISABLE = 0x21
K_WRITE_BUFFER = 0x22
K_COMMIT = 0x24
K_BLANK = 0x25

KERNEL_CHECKSUM_CONST = 0x5AA5A55A   # 32-bit payload checksum the uploader uses


class KernelClient:
    """Talk to a reflashing kernel once it is running in the ECU's RAM.

    NoDiCE does not yet have a SH7058 CAN kernel to upload (that is a licence /
    build decision, see the platform module), so on a real car this is never
    reached. It exists so the read/flash protocol can be written and tested
    against the simulated ECU now, ready for a kernel later.
    """

    def __init__(self, channel, tx_id=REQ_ID, rx_id=RESP_ID, timeout_ms=3000):
        self.link = IsoTpLink(channel, tx_id, rx_id, extended=False, padding=0x00,
                              timeout_ms=timeout_ms)
        self.timeout_ms = timeout_ms

    def _command(self, sub, body=b"", timeout_ms=None):
        payload = bytearray([(KERNEL_COMM >> 8) & 0xFF, KERNEL_COMM & 0xFF, sub]) + bytes(body)
        try:
            self.link.send(payload, timeout_ms or self.timeout_ms)
            reply = self.link.recv(timeout_ms or self.timeout_ms)
        except IsoTpError as exc:
            raise SubaruError(f"no answer from the kernel (0x{sub:02X}: {exc})") from exc
        if len(reply) < 3 or reply[0] != ((KERNEL_COMM >> 8) & 0xFF) or reply[1] != (KERNEL_COMM & 0xFF):
            raise SubaruError(f"not a kernel reply: {bytes(reply).hex()}")
        if reply[2] != (sub | 0x40):
            raise SubaruError(f"kernel refused 0x{sub:02X} (said 0x{reply[2]:02X})")
        return bytes(reply[3:])

    def kernel_id(self):
        return self._command(K_ID).decode("latin-1").strip("\x00").strip() or None

    def read_area(self, addr, length):
        """Read `length` bytes from `addr` (one kernel reply)."""
        body = bytes([(addr >> 24) & 0xFF, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF,
                      (length >> 8) & 0xFF, length & 0xFF])
        return self._command(K_READ_AREA, body)[:length]

    def crc32(self, addr, length):
        body = bytes([(addr >> 24) & 0xFF, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF,
                      (length >> 16) & 0xFF, (length >> 8) & 0xFF, length & 0xFF])
        data = self._command(K_CRC, body)
        return int.from_bytes(data[:4], "big")


def kernel_payload_checksum(payload):
    """The 32-bit checksum the kernel uploader appends: 0x5AA5A55A minus the
    sum of the big-endian 32-bit words of the payload."""
    total = 0
    for i in range(0, len(payload) - 3, 4):
        total += int.from_bytes(payload[i:i + 4], "big")
    return (KERNEL_CHECKSUM_CONST - total) & 0xFFFFFFFF
