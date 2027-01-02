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
K_ERASE = 0x23
K_COMMIT = 0x24
K_BLANK = 0x25
# External Microwire EEPROM (immobiliser/VIN/adaptation), for ECU cloning.
K_EEPROM_INFO = 0x30
K_EEPROM_READ = 0x31
K_EEPROM_WRITE = 0x32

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

    # -- write path (erase / program) ---------------------------------------

    def flash_enable(self):
        """Ready the chip's erase/write microcode and unlock writing. Returns
        the kernel's status byte (0 = ready)."""
        data = self._command(K_FLASH_ENABLE)
        status = data[0] if data else 0xFF
        if status != 0:
            raise SubaruError(f"the kernel could not enable flashing (status 0x{status:02X})")
        return status

    def flash_disable(self):
        self._command(K_FLASH_DISABLE)

    def erase_block(self, addr):
        """Erase the flash block that starts at `addr`. Returns 0 on success."""
        body = addr.to_bytes(4, "big")
        result = int.from_bytes(self._command(K_ERASE, body)[:4], "big")
        if result != 0:
            raise SubaruError(f"erase of block 0x{addr:06X} failed (code 0x{result:08X})")
        return result

    def write_block(self, addr, data):
        """Program `data` (a multiple of 128 bytes) at `addr`; the kernel reads
        each block back and verifies it. Returns 0 on success."""
        if len(data) % 128:
            raise ValueError("a Subaru flash write must be a multiple of 128 bytes")
        body = addr.to_bytes(4, "big") + bytes(data)
        result = int.from_bytes(self._command(K_WRITE_BUFFER, body)[:4], "big")
        if result != 0:
            raise SubaruError(f"write at 0x{addr:06X} failed (code 0x{result:08X})")
        return result

    # -- external EEPROM (for cloning) --------------------------------------

    def eeprom_info(self):
        """Ask the kernel about the external Microwire EEPROM. Returns its size
        in bytes, or None if no chip answers (e.g. the wiring isn't traced for
        this ECU so the kernel refuses)."""
        try:
            data = self._command(K_EEPROM_INFO)
        except SubaruError:
            return None
        if len(data) < 3 or data[0] != 1:
            return None
        return int.from_bytes(data[1:3], "big")

    def eeprom_read(self, addr, length):
        """Read `length` bytes from byte address `addr` of the EEPROM."""
        body = bytes([(addr >> 8) & 0xFF, addr & 0xFF,
                      (length >> 8) & 0xFF, length & 0xFF])
        return self._command(K_EEPROM_READ, body)[:length]

    def eeprom_write(self, addr, data):
        """Write `data` at byte address `addr`; the kernel reads it back and
        compares. Returns 0 on success."""
        body = bytes([(addr >> 8) & 0xFF, addr & 0xFF]) + bytes(data)
        result = self._command(K_EEPROM_WRITE, body)
        status = result[0] if result else 0xFF
        if status != 0:
            raise SubaruError(
                f"EEPROM write at 0x{addr:04X} failed (status 0x{status:02X}); "
                "nothing was confirmed written")
        return status


# ---------------------------------------------------------------------------
# Denso upload encryption (the stock boot loader decrypts the uploaded kernel)
# ---------------------------------------------------------------------------
# A clean-room reimplementation of the per-32-bit-word transform the Subaru
# Denso CAN boot loader uses on a downloaded kernel: four rounds with a small
# key table and a 32-entry nibble substitution (facts from the open FastECU
# protocol, like the seed/key above). The ECU decrypts on receipt, so NoDiCE
# must encrypt the kernel with the same transform or the ECU stores garbage.

_CRYPT_XFORM = (
    0x5, 0x6, 0x7, 0x1, 0x9, 0xC, 0xD, 0x8, 0xA, 0xD, 0x2, 0xB, 0xF, 0x4, 0x0, 0x3,
    0xB, 0x4, 0x6, 0x0, 0xF, 0x2, 0xD, 0x9, 0x5, 0xC, 0x1, 0xA, 0x3, 0xD, 0xE, 0x8,
)
_ENCRYPT_KEYS = (0xC85B, 0x32C0, 0xE282, 0x92A0)
_DECRYPT_KEYS = (0x92A0, 0xE282, 0x32C0, 0xC85B)


def _crypt_word(word, keys):
    w = word & 0xFFFFFFFF
    for k in keys:
        widx = w & 0xFFFF
        wenc = (w >> 16) & 0xFFFF
        index = (widx ^ k) & 0xFFFF
        index = (index + (index << 16)) & 0xFFFFFFFF
        ek = 0
        for n in range(4):
            ek += _CRYPT_XFORM[(index >> (n * 4)) & 0x1F] << (n * 4)
        ek &= 0xFFFF
        ek = ((ek >> 3) + (ek << 13)) & 0xFFFF
        w = (((ek ^ wenc) & 0xFFFF) + ((widx << 16) & 0xFFFF0000)) & 0xFFFFFFFF
    w = ((w >> 16) + ((w << 16) & 0xFFFFFFFF)) & 0xFFFFFFFF
    return w


def _crypt(buf, keys):
    buf = bytes(buf)
    out = bytearray()
    for i in range(0, len(buf) & ~3, 4):
        w = int.from_bytes(buf[i:i + 4], "big")
        out += _crypt_word(w, keys).to_bytes(4, "big")
    return bytes(out)


def encrypt_payload(buf):
    """Encrypt a kernel payload for upload (what NoDiCE sends)."""
    return _crypt(buf, _ENCRYPT_KEYS)


def decrypt_payload(buf):
    """Decrypt an uploaded payload (what the ECU does on receipt)."""
    return _crypt(buf, _DECRYPT_KEYS)


# ---------------------------------------------------------------------------
# Stock boot loader: session, seed/key unlock, and kernel upload
# ---------------------------------------------------------------------------
# These are the fixed commands the Subaru Denso CAN ECU answers in its own boot
# loader, before any kernel is running (UDS-style services over ISO-TP
# 0x7E0/0x7E8): session 0x10, security access 0x27, RequestDownload 0x34,
# TransferData 0xB6, RequestTransferExit 0x37, and the 0x31 routine that jumps
# to the uploaded kernel. Byte sequences are facts from the open FastECU
# protocol. NEVER TESTED on a real car.

UPLOAD_BLOCK = 128              # the boot loader takes 128-byte TransferData blocks

# Stage-1 power-up handshake, for recovering an ECU that an interrupted flash
# left hanging. VERIFIED in Ghidra on the stock ROM: right after reset the boot
# loader (FUN_0000065c) decides whether to run the application by reading the
# app-entry vector words at the top of flash; if they are still valid it jumps
# straight into the app. For a short window it instead listens on EXTENDED CAN
# id 0x000FFFFE, and a frame [FF 86 00 00 00 00 00 00] (matcher FUN_0000089e:
# byte0==0xFF, byte1==0x86, rest 0) holds it in the loader. Only then do the
# normal stage-2 services (0x7E0/0x7E8) answer. So to rescue an ECU that jumped
# into a half-written app and hung, power-cycle it and spam this frame as it
# boots, then run the usual unlock + kernel upload. NEVER TESTED on a car.
STAGE1_EXT_ID = 0x000FFFFE
STAGE1_MESSAGE = bytes((0xFF, 0x86, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00))


def send_stage1_probe(channel):
    """Send one stage-1 'stay in the loader' frame (the recovery handshake)."""
    from ..can.frame import CanFrame
    channel.send(CanFrame(can_id=STAGE1_EXT_ID, data=STAGE1_MESSAGE, extended=True))


def explain_refusal(service, reply):
    """If `reply` is a negative response (0x7F) to `service`, return a plain
    message; otherwise None. The running Subaru application refuses a flash
    request (0x10 programming session) when conditions are wrong -- the repo
    teardown lists battery >= 14.0 V, battery < 10 V, engine from ~100 rpm, or
    the car rolling. The ECU answers 0x7F with an NRC; 0x22 (conditions not
    correct) is the usual one for these. We can't tell which condition from the
    NRC alone, so we name them all."""
    reply = bytes(reply or b"")
    if len(reply) < 3 or reply[0] != 0x7F or reply[1] != service:
        return None
    nrc = reply[2]
    if nrc in (0x22, 0x7E, 0x7F, 0x13, 0x21):
        return (
            "The ECU refused to start a flash. On this ECU that usually means a "
            "condition isn't right: the engine is running, the car is moving, or "
            "the battery voltage is out of range (it won't flash at 14.0 V or "
            "more, or under 10 V -- a battery charger alone can push it past 14 "
            "V). Key on with the engine off, car stopped, healthy battery and no "
            f"charger, then try again. (ECU said 0x7F 0x{service:02X} 0x{nrc:02X}.)")
    return None


class BootstrapClient:
    """Drive the stock boot loader to unlock the ECU and upload + start a
    kernel. `seed_to_key` is the platform's key function (stock/COBB/EcuTek)."""

    def __init__(self, channel, seed_to_key, tx_id=REQ_ID, rx_id=RESP_ID, timeout_ms=2000):
        self.link = IsoTpLink(channel, tx_id, rx_id, extended=False, padding=0x00,
                              timeout_ms=timeout_ms)
        self.seed_to_key = seed_to_key
        self.timeout_ms = timeout_ms

    def _ask(self, payload, timeout_ms=None):
        try:
            self.link.send(bytes(payload), timeout_ms or self.timeout_ms)
            return self.link.recv(timeout_ms or self.timeout_ms)
        except IsoTpError as exc:
            raise SubaruError(f"no answer from the boot loader ({exc})") from exc

    def _expect(self, payload, want, timeout_ms=None):
        reply = self._ask(payload, timeout_ms)
        if len(reply) < len(want) or bytes(reply[:len(want)]) != bytes(want):
            raise SubaruError(
                f"boot loader refused {bytes(payload).hex()} "
                f"(said {bytes(reply).hex() or 'nothing'})")
        return bytes(reply)

    def start_session(self):
        """Open the programming session; returns which session modes answered."""
        modes = []
        last_reply = b""
        for req, resp in ((0x03, 0x03), (0x43, 0x43)):
            try:
                last_reply = self._ask([0x10, req])
            except SubaruError:
                continue
            if len(last_reply) >= 2 and last_reply[0] == 0x50 and last_reply[1] == resp:
                modes.append(req)
        if not modes:
            # The running app refuses when conditions are wrong (voltage, rpm,
            # rolling) -- turn that into a plain message instead of raw hex.
            friendly = explain_refusal(0x10, last_reply)
            if friendly:
                raise SubaruError(friendly)
            raise SubaruError("the ECU would not enter a programming session (0x10)")
        return modes

    def unlock(self):
        """Security-access seed/key handshake (0x27)."""
        reply = self._expect([0x27, 0x01], [0x67, 0x01])
        seed = reply[2:6]
        if len(seed) < 4:
            raise SubaruError("the ECU's seed was too short")
        key = self.seed_to_key(seed[:4])
        self._expect([0x27, 0x02] + list(key), [0x67, 0x02])

    def set_programming_session(self, modes):
        sub = 0x02 if 0x03 in modes else 0x42
        self._expect([0x10, sub], [0x50, sub])

    def request_download(self, addr, length):
        body = [0x34, 0x04, 0x33,
                (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF,
                (length >> 16) & 0xFF, (length >> 8) & 0xFF, length & 0xFF]
        self._expect(body, [0x74, 0x20])

    def transfer_block(self, addr, data):
        body = [0xB6, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF] + list(data)
        reply = self._ask(body)
        if reply and reply[0] == 0x7F:
            raise SubaruError(f"the boot loader rejected a block at 0x{addr:06X}")

    def transfer_exit(self):
        self._expect([0x37], [0x77])

    def jump_to_kernel(self):
        self._expect([0x31, 0x01, 0x02, 0x02, 0x02], [0x71])


def build_kernel_payload(image, start_addr, block=UPLOAD_BLOCK):
    """Pad a kernel image to a whole number of upload blocks, append the
    boot-loader payload checksum (last 4 bytes), and encrypt it -- the exact
    bytes the ECU expects to receive."""
    image = bytes(image)
    padded = image + b"\x00" * ((-len(image)) % 4)
    nblocks = (len(padded) + block - 1) // block
    data_len = nblocks * block
    padded = padded.ljust(data_len, b"\x00")
    body = bytearray(padded[:-4])                 # checksum replaces the last word
    chk = kernel_payload_checksum(body)
    body += chk.to_bytes(4, "big")
    return encrypt_payload(body), data_len


def upload_kernel(channel, image, seed_to_key, start_addr=KERNEL_START_ADDR,
                  on_status=None):
    """Unlock the ECU and upload + start `image` as a RAM kernel. Returns a
    KernelClient once the kernel answers its ID."""
    say = on_status or (lambda m: None)
    boot = BootstrapClient(channel, seed_to_key)
    say("Opening the programming session...")
    modes = boot.start_session()
    say("Unlocking the ECU (seed/key)...")
    boot.unlock()
    boot.set_programming_session(modes)
    payload, data_len = build_kernel_payload(image, start_addr)
    say(f"Uploading the kernel ({data_len} bytes)...")
    boot.request_download(start_addr, data_len)
    for off in range(0, data_len, UPLOAD_BLOCK):
        boot.transfer_block(start_addr + off, payload[off:off + UPLOAD_BLOCK])
    boot.transfer_exit()
    say("Starting the kernel...")
    boot.jump_to_kernel()
    client = KernelClient(channel)
    kid = client.kernel_id()
    if not kid:
        raise SubaruError("the kernel did not answer after upload")
    say(f"Kernel running ({kid}).")
    return client


def kernel_payload_checksum(payload):
    """The 32-bit checksum the kernel uploader appends: 0x5AA5A55A minus the
    sum of the big-endian 32-bit words of the payload."""
    total = 0
    for i in range(0, len(payload) - 3, 4):
        total += int.from_bytes(payload[i:i + 4], "big")
    return (KERNEL_CHECKSUM_CONST - total) & 0xFFFFFFFF
