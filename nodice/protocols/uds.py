"""ISO 14229 (UDS) client, riding on the ISO-TP transport.

A clean-room implementation of the diagnostic services NoDiCE needs on the
UDS platforms (P1_UDS, P2_UDS, P3, SPA, Ford_UDS, Haval_UDS): session control,
read-data-by-identifier (VIN / config), read + clear DTCs, read memory, and the
request-download / transfer-data / request-transfer-exit sequence used to read
and (in principle) flash. Security access is included for completeness.

None of this has been run on a car. Every UDS platform is flagged NEVER TESTED
in the UI, and flashing stays disabled until a platform is proven.
"""

from .isotp import IsoTpLink, IsoTpError

# Services (request SIDs). Positive responses echo SID + 0x40.
SESSION_CONTROL = 0x10
ECU_RESET = 0x11
CLEAR_DTC = 0x14
READ_DTC = 0x19
READ_BY_ID = 0x22
READ_MEMORY = 0x23
SECURITY_ACCESS = 0x27
TESTER_PRESENT = 0x3E
ROUTINE_CONTROL = 0x31
REQUEST_DOWNLOAD = 0x34
REQUEST_UPLOAD = 0x35
TRANSFER_DATA = 0x36
TRANSFER_EXIT = 0x37

RESPONSE_PENDING = 0x78   # NRC "requestCorrectlyReceived-ResponsePending"

# A few common Data Identifiers (ISO 14229 Annex C).
DID_VIN = 0xF190
DID_ECU_SERIAL = 0xF18C
DID_SW_VERSION = 0xF189
DID_SYSTEM_SUPPLIER_ID = 0xF18A

# Negative Response Codes worth naming for the user.
_NRC = {
    0x10: "general reject",
    0x11: "service not supported",
    0x12: "sub-function not supported",
    0x13: "wrong message length",
    0x22: "conditions not correct",
    0x24: "request sequence error",
    0x31: "request out of range",
    0x33: "security access denied",
    0x35: "invalid key",
    0x36: "exceeded number of attempts",
    0x37: "required time delay not expired",
    0x72: "programming failure",
    0x7E: "sub-function not supported in active session",
    0x7F: "service not supported in active session",
}


# Negative-response codes that mean "you have to unlock the ECU first": the
# command itself is fine, the ECU just wants security access (the PIN) before it
# will do it. Reading memory (0x23) on a Volvo UDS ECU is normally gated this way.
_NEEDS_UNLOCK = {0x33, 0x35, 0x36, 0x37}

# A plain, actionable sentence per code, for the user. Kept separate from the
# short _NRC name so messages can explain what to do, not just what went wrong.
_NRC_ADVICE = {
    0x10: "The ECU rejected the request without saying why.",
    0x11: "This ECU doesn't support that command.",
    0x12: "This ECU doesn't support that form of the command.",
    0x13: "The request was the wrong length for this ECU.",
    0x22: "The ECU won't do this in its current state (for example the engine is "
          "running, or it isn't in the right diagnostic session).",
    0x24: "The command arrived out of order -- a step it expects first was missed.",
    0x31: "The address or size isn't valid for this ECU -- wrong for this software, "
          "or not readable/writable here.",
    0x33: "The ECU needs a security unlock (its PIN) before it will do this.",
    0x35: "The security unlock was refused -- the PIN/key was wrong.",
    0x36: "Too many failed unlock attempts: the ECU has locked out security access. "
          "Turn the ignition off and on, then wait before trying again.",
    0x37: "The ECU is making you wait before the next unlock attempt.",
    0x72: "The ECU reported a programming failure.",
    0x7E: "This ECU doesn't support that command in the current session.",
    0x7F: "This ECU doesn't support that command in the current session.",
}


def advice(nrc):
    """A plain, actionable sentence for a negative-response code, or '' if none."""
    return _NRC_ADVICE.get(nrc, "")


class UdsError(Exception):
    """A UDS negative response. `.nrc` is the raw code."""

    def __init__(self, sid, nrc):
        self.sid = sid
        self.nrc = nrc
        name = _NRC.get(nrc, f"code 0x{nrc:02X}")
        super().__init__(f"ECU refused service 0x{sid:02X}: {name}")

    @property
    def needs_unlock(self):
        """True when the ECU refused because it wants security access (the PIN)
        first, not because the command or address is wrong."""
        return self.nrc in _NEEDS_UNLOCK

    @property
    def advice(self):
        """A plain, actionable sentence for the user, or '' if none."""
        return _NRC_ADVICE.get(self.nrc, "")


class UdsClient:
    """UDS requests over an ISO-TP link, with negative-response handling and
    automatic retry on the "response pending" (0x78) code."""

    def __init__(self, link: IsoTpLink, timeout_ms=2000, pending_retries=30):
        self.link = link
        self.timeout_ms = timeout_ms
        self.pending_retries = pending_retries

    def request(self, payload, timeout_ms=None):
        """Send a service request and return the response payload (SID byte and
        any sub-function echo still included). Raises UdsError on a negative
        response, IsoTpError on a transport failure."""
        timeout_ms = timeout_ms or self.timeout_ms
        payload = bytes(payload)
        sid = payload[0]
        self.link.send(payload, timeout_ms)
        for _ in range(self.pending_retries + 1):
            resp = self.link.recv(timeout_ms)
            if not resp:
                raise IsoTpError("Empty UDS response")
            if resp[0] == 0x7F:
                nrc = resp[2] if len(resp) > 2 else 0x10
                if nrc == RESPONSE_PENDING:
                    continue          # ECU busy; it will answer again
                raise UdsError(resp[1] if len(resp) > 1 else sid, nrc)
            if resp[0] != (sid + 0x40) & 0xFF:
                raise UdsError(sid, 0x10)   # unexpected positive SID
            return resp
        raise IsoTpError("ECU kept replying 'response pending' past the retry limit")

    # -- sessions / housekeeping ---------------------------------------------
    def session(self, session_type=0x03):
        """Diagnostic Session Control. 0x01 default, 0x03 extended, 0x02 programming."""
        return self.request([SESSION_CONTROL, session_type])

    def tester_present(self, suppress=True):
        return self.request([TESTER_PRESENT, 0x80 if suppress else 0x00])

    def ecu_reset(self, reset_type=0x01):
        return self.request([ECU_RESET, reset_type])

    # -- identity ------------------------------------------------------------
    def read_did(self, did):
        """Read Data By Identifier; returns the raw data bytes (DID stripped)."""
        resp = self.request([READ_BY_ID, (did >> 8) & 0xFF, did & 0xFF])
        return resp[3:]   # 0x62 <did_hi> <did_lo> <data...>

    def read_vin(self):
        try:
            return self.read_did(DID_VIN).decode("latin-1").strip("\x00 ")
        except (UdsError, IsoTpError):
            return None

    # -- trouble codes -------------------------------------------------------
    def read_dtcs(self, status_mask=0xFF):
        """Read DTC Information, sub-function 0x02 (reportDTCByStatusMask).
        Returns a list of (dtc_3byte_int, status_byte)."""
        resp = self.request([READ_DTC, 0x02, status_mask])
        body = resp[3:]   # 0x59 0x02 <availabilityMask> then 4-byte records
        out = []
        for i in range(0, len(body) - 3, 4):
            dtc = (body[i] << 16) | (body[i + 1] << 8) | body[i + 2]
            out.append((dtc, body[i + 3]))
        return out

    def clear_dtcs(self, group=0xFFFFFF):
        return self.request([CLEAR_DTC, (group >> 16) & 0xFF,
                             (group >> 8) & 0xFF, group & 0xFF])

    # -- memory --------------------------------------------------------------
    def read_memory_by_address(self, address, size, addr_bytes=4, size_bytes=2):
        """Read Memory By Address (0x23). The address-and-length-format byte
        packs the byte-widths of the size and address fields."""
        fmt = ((size_bytes & 0x0F) << 4) | (addr_bytes & 0x0F)
        req = [READ_MEMORY, fmt]
        req += list(address.to_bytes(addr_bytes, "big"))
        req += list(size.to_bytes(size_bytes, "big"))
        return self.request(req)[1:]

    # -- security access -----------------------------------------------------
    def request_seed(self, level=0x01):
        """Returns the seed bytes for a security level (odd sub-function)."""
        return self.request([SECURITY_ACCESS, level])[2:]

    def send_key(self, level_send, key):
        """Send the computed key (even sub-function = seed level + 1)."""
        return self.request([SECURITY_ACCESS, level_send, *bytes(key)])

    def unlock(self, key_fn, level=0x01):
        """Full security handshake: request a seed, compute the key with
        `key_fn(seed_bytes) -> key_bytes`, send it. Returns the ECU's reply.

        The seed->key algorithm is specific to each ECU and is NOT public, so
        `key_fn` has to be supplied by the caller. Without it, flashing a UDS
        ECU stops here -- which is expected until a real key is known."""
        seed = self.request_seed(level)
        if all(b == 0 for b in seed):
            return None                       # already unlocked (all-zero seed)
        return self.send_key(level + 1, key_fn(bytes(seed)))

    # -- programming (request download / transfer / exit) --------------------
    def request_download(self, address, size, addr_bytes=4, size_bytes=4,
                         data_format=0x00):
        """Request Download (0x34). Returns the ECU's max block length (the most
        bytes it will take per Transfer Data request, data byte included)."""
        alfid = ((size_bytes & 0x0F) << 4) | (addr_bytes & 0x0F)
        req = [REQUEST_DOWNLOAD, data_format, alfid]
        req += list(address.to_bytes(addr_bytes, "big"))
        req += list(size.to_bytes(size_bytes, "big"))
        resp = self.request(req)
        # 0x74 <lengthFormatIdentifier> <maxNumberOfBlockLength...>
        n = (resp[1] >> 4) & 0x0F
        return int.from_bytes(resp[2:2 + n], "big") if n else 0

    def request_upload(self, address, size, addr_bytes=4, size_bytes=4,
                       data_format=0x00):
        """Request Upload (0x35) -- same shape as download, for reading."""
        alfid = ((size_bytes & 0x0F) << 4) | (addr_bytes & 0x0F)
        req = [REQUEST_UPLOAD, data_format, alfid]
        req += list(address.to_bytes(addr_bytes, "big"))
        req += list(size.to_bytes(size_bytes, "big"))
        resp = self.request(req)
        n = (resp[1] >> 4) & 0x0F
        return int.from_bytes(resp[2:2 + n], "big") if n else 0

    def transfer_data(self, block_counter, data):
        """Transfer Data (0x36). `block_counter` wraps 0x00..0xFF, starting 1."""
        return self.request([TRANSFER_DATA, block_counter & 0xFF, *bytes(data)])

    def transfer_exit(self):
        """Request Transfer Exit (0x37)."""
        return self.request([TRANSFER_EXIT])

    def download(self, address, data, addr_bytes=4, size_bytes=4, max_block=None,
                 on_progress=None):
        """Write `data` to `address`: request download, stream it in blocks the
        ECU's max-block-length allows, then transfer exit. Returns bytes written.
        This is the standard sequence; a real flash still needs the ECU unlocked
        first (see unlock) and usually an erase routine (see routine_control)."""
        on_progress = on_progress or (lambda n: None)
        allowed = self.request_download(address, len(data), addr_bytes, size_bytes)
        # maxNumberOfBlockLength includes the service + counter bytes (2).
        block = max(1, (allowed or (max_block or 0) or 0x102) - 2)
        counter = 1
        sent = 0
        while sent < len(data):
            chunk = data[sent:sent + block]
            self.transfer_data(counter, chunk)
            counter = (counter + 1) & 0xFF
            sent += len(chunk)
            on_progress(sent)
        self.transfer_exit()
        return sent

    def upload(self, address, size, addr_bytes=4, size_bytes=4, max_block=None,
               on_progress=None):
        """Read `size` bytes from `address` via request upload + transfer data."""
        on_progress = on_progress or (lambda n: None)
        allowed = self.request_upload(address, size, addr_bytes, size_bytes)
        block = max(1, (allowed or (max_block or 0) or 0x102) - 1)
        out = bytearray()
        counter = 1
        while len(out) < size:
            resp = self.transfer_data(counter, b"")   # some ECUs want the counter only
            out.extend(resp[2:])
            counter = (counter + 1) & 0xFF
            on_progress(len(out))
            if len(resp) <= 2:
                break
        self.transfer_exit()
        return bytes(out[:size])

    def routine_control(self, sub_function, routine_id, data=b""):
        """Routine Control (0x31): 0x01 start, 0x02 stop, 0x03 results. Used to
        run an erase routine before a download on most UDS ECUs."""
        req = [ROUTINE_CONTROL, sub_function,
               (routine_id >> 8) & 0xFF, routine_id & 0xFF, *bytes(data)]
        return self.request(req)

    # Routine id the old VolvoTools used for the flash-erase routine.
    ERASE_ROUTINE = 0xFF00

    def erase(self, address, size, addr_bytes=4, size_bytes=4):
        """Erase a flash region before writing it, exactly as the old tool did:
        Routine Control start (0x31 0x01) of routine 0xFF00, with the 4-byte
        address and 4-byte size as the routine's data -- i.e.
        `31 01 FF 00 <addr:4> <size:4>`, and the ECU answers `71 01 FF 00 ..`.

        The old UDS flasher ran this before transferring each chunk; without it
        a real UDS ECU rejects the download. NEVER TESTED on a car."""
        data = bytes(int(address).to_bytes(addr_bytes, "big")
                     + int(size).to_bytes(size_bytes, "big"))
        return self.routine_control(0x01, self.ERASE_ROUTINE, data)

    # Routine ids the old VolvoTools used around the secondary bootloader.
    START_BOOTLOADER_ROUTINE = 0x0301
    VALID_APP_ROUTINE = 0x0304

    def start_bootloader(self, call_address):
        """Start the secondary bootloader just downloaded to RAM: Routine Control
        start of routine 0x0301 with the 4-byte entry address as its data
        (`31 01 03 01 <call:4>`, ECU answers `71 01 03 01`). This is the old
        tool's startRoutine. NEVER TESTED on a car."""
        return self.routine_control(0x01, self.START_BOOTLOADER_ROUTINE,
                                    int(call_address).to_bytes(4, "big"))

    def check_valid_application(self):
        """Ask the ECU to check the application it now holds is valid, after the
        flash: Routine Control start of routine 0x0304 (`31 01 03 04`). The old
        tool's checkValidApplication, run once writing is done. NEVER TESTED."""
        return self.routine_control(0x01, self.VALID_APP_ROUTINE)
