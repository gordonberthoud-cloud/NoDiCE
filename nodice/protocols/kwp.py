"""KWP2000 (ISO 14230) client, riding on the ISO-TP transport.

KWP2000 predates UDS and shares its shape: a service byte, a positive response
of service+0x40, and a 0x7F negative response. The service numbers differ, so
this is a thin sibling of the UDS client rather than the same class. Used by
the Ford_KWP platform; VAG (which wraps KWP in its own TP2.0 transport) uses
the service layer here on top of tp20.TP20Link.

Clean-room from the published standard; never run on a car.
"""

from .isotp import IsoTpError

# KWP2000 service IDs.
START_DIAGNOSTIC_SESSION = 0x10
ECU_RESET = 0x11
READ_DTC_BY_STATUS = 0x18
CLEAR_DTC = 0x14
READ_ECU_IDENTIFICATION = 0x1A
READ_MEMORY_BY_ADDRESS = 0x23
SECURITY_ACCESS = 0x27
TESTER_PRESENT = 0x3E
REQUEST_DOWNLOAD = 0x34
REQUEST_UPLOAD = 0x35
TRANSFER_DATA = 0x36
REQUEST_TRANSFER_EXIT = 0x37

RESPONSE_PENDING = 0x78

_NRC = {
    0x10: "general reject",
    0x11: "service not supported",
    0x12: "sub-function not supported",
    0x22: "conditions not correct",
    0x31: "request out of range",
    0x33: "security access denied",
    0x35: "invalid key",
    0x36: "exceeded number of attempts",
    0x78: "response pending",
}


class KwpError(Exception):
    def __init__(self, sid, nrc):
        self.sid = sid
        self.nrc = nrc
        name = _NRC.get(nrc, f"code 0x{nrc:02X}")
        super().__init__(f"ECU refused service 0x{sid:02X}: {name}")


class KwpClient:
    """KWP2000 requests over any link exposing send()/recv() (ISO-TP or TP2.0)."""

    def __init__(self, link, timeout_ms=2000, pending_retries=30):
        self.link = link
        self.timeout_ms = timeout_ms
        self.pending_retries = pending_retries

    def request(self, payload, timeout_ms=None):
        timeout_ms = timeout_ms or self.timeout_ms
        payload = bytes(payload)
        sid = payload[0]
        self.link.send(payload, timeout_ms)
        for _ in range(self.pending_retries + 1):
            resp = self.link.recv(timeout_ms)
            if not resp:
                raise IsoTpError("Empty KWP response")
            if resp[0] == 0x7F:
                nrc = resp[2] if len(resp) > 2 else 0x10
                if nrc == RESPONSE_PENDING:
                    continue
                raise KwpError(resp[1] if len(resp) > 1 else sid, nrc)
            if resp[0] != (sid + 0x40) & 0xFF:
                raise KwpError(sid, 0x10)
            return resp
        raise IsoTpError("ECU kept replying 'response pending' past the retry limit")

    def start_session(self, mode=0x85):
        return self.request([START_DIAGNOSTIC_SESSION, mode])

    def tester_present(self, suppress=True):
        return self.request([TESTER_PRESENT, 0x02 if suppress else 0x01])

    def read_identification(self, option=0x80):
        """Read ECU Identification; returns the record bytes."""
        return self.request([READ_ECU_IDENTIFICATION, option])[2:]

    def read_dtcs(self, group=0x0000, status=0x00):
        """Read DTC By Status; returns a list of (dtc_2byte_int, status_byte)."""
        resp = self.request([READ_DTC_BY_STATUS, status,
                             (group >> 8) & 0xFF, group & 0xFF])
        body = resp[2:]      # 0x58 <count> then 3-byte records (hi, lo, status)
        out = []
        for i in range(0, len(body) - 2, 3):
            out.append(((body[i] << 8) | body[i + 1], body[i + 2]))
        return out

    def clear_dtcs(self, group=0xFF00):
        return self.request([CLEAR_DTC, (group >> 8) & 0xFF, group & 0xFF])

    def read_memory_by_address(self, address, size):
        """Read Memory By Address: 3-byte address + 1-byte length (classic KWP)."""
        req = [READ_MEMORY_BY_ADDRESS,
               (address >> 16) & 0xFF, (address >> 8) & 0xFF, address & 0xFF,
               size & 0xFF]
        return self.request(req)[1:]

    def request_seed(self, level=0x01):
        return self.request([SECURITY_ACCESS, level])[2:]

    def send_key(self, level_send, key):
        return self.request([SECURITY_ACCESS, level_send, *bytes(key)])

    def unlock(self, key_fn, level=0x01):
        """Seed/key handshake. `key_fn(seed)->key` is ECU-specific and not
        public, so a real flash supplies it; without it, flashing stops here."""
        seed = self.request_seed(level)
        if all(b == 0 for b in seed):
            return None
        return self.send_key(level + 1, key_fn(bytes(seed)))

    # -- programming (classic KWP2000 download) ------------------------------
    def request_download(self, address, size, data_format=0x00):
        """Request Download (0x34): 3-byte address, format byte, 3-byte size.
        Returns the ECU's max block length if it reports one, else 0."""
        req = [REQUEST_DOWNLOAD,
               (address >> 16) & 0xFF, (address >> 8) & 0xFF, address & 0xFF,
               data_format,
               (size >> 16) & 0xFF, (size >> 8) & 0xFF, size & 0xFF]
        resp = self.request(req)
        return resp[1] if len(resp) > 1 else 0

    def transfer_data(self, data):
        """Transfer Data (0x36). KWP2000 carries no block counter."""
        return self.request([TRANSFER_DATA, *bytes(data)])

    def request_transfer_exit(self):
        return self.request([REQUEST_TRANSFER_EXIT])

    def download(self, address, data, block=0x80, on_progress=None):
        """Request download, stream the bytes, request transfer exit. The ECU
        must be unlocked first (see unlock); real flashing also needs the
        platform's SBL, which clean-room code can't supply."""
        on_progress = on_progress or (lambda n: None)
        reported = self.request_download(address, len(data))
        step = max(1, (reported or block))
        sent = 0
        while sent < len(data):
            chunk = data[sent:sent + step]
            self.transfer_data(chunk)
            sent += len(chunk)
            on_progress(sent)
        self.request_transfer_exit()
        return sent

    # -- reading out (classic KWP2000 upload) --------------------------------
    def request_upload(self, address, size, data_format=0x00):
        """Request Upload (0x35): 3-byte address, format byte, 3-byte size.
        Returns the ECU's reported max block length if it gives one, else 0.
        Mirror of request_download -- the tester asks to read a block, then
        pulls it with transfer_data."""
        req = [REQUEST_UPLOAD,
               (address >> 16) & 0xFF, (address >> 8) & 0xFF, address & 0xFF,
               data_format,
               (size >> 16) & 0xFF, (size >> 8) & 0xFF, size & 0xFF]
        resp = self.request(req)
        return resp[1] if len(resp) > 1 else 0

    def upload(self, address, size, block=0x80, on_progress=None):
        """Read `size` bytes from `address` via Request Upload (0x35) then
        repeated Transfer Data (0x36) reads, finishing with Request Transfer
        Exit (0x37). Each Transfer Data positive response carries the next run
        of memory bytes (0x76 then the data).

        Classic KWP2000, clean-room from the published standard; NEVER tested
        on a car. EDC17 over TP2.0 is the intended first user -- the exact
        upload format and addressing still need proving against a known-good
        read of the owner's own ECU before this is trusted."""
        on_progress = on_progress or (lambda n: None)
        reported = self.request_upload(address, size)
        step = max(1, (reported or block))
        out = bytearray()
        while len(out) < size:
            resp = self.transfer_data(b"")      # 0x36 with no data = "send me more"
            payload = resp[1:]                  # drop the 0x76 response SID
            if not payload:
                break                           # ECU signalled no more data
            out.extend(payload)
            on_progress(min(len(out), size))
        self.request_transfer_exit()
        return bytes(out[:size])
