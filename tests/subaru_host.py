"""A simulated Subaru Denso SH7058 ECU for the Subaru tests.

It speaks ISO-TP over an in-memory CAN bus (tester id 0x7E0, ECU 0x7E8) and
answers the SSM requests NoDiCE's logger/identify send, plus the reflashing
kernel's 0xBEEF commands (so the kernel read protocol can be exercised without
a real chip). It runs in a background thread, like a real ECU, so multi-frame
ISO-TP with flow control works the same as on the car.

No hardware and no car: this just proves NoDiCE shapes the bytes correctly.
"""

import threading
from collections import deque

from nodice.can.channel import CanChannel
from nodice.can.frame import CanFrame
from nodice.protocols.isotp import IsoTpLink, IsoTpError
from nodice.protocols import subaru as proto


class _Bus:
    """Two one-way lanes between the tester and the ECU, thread-safe."""

    def __init__(self):
        self.to_ecu = deque()
        self.to_tester = deque()
        self.lock = threading.Lock()


class BusChannel(CanChannel):
    """One endpoint of the in-memory bus."""

    def __init__(self, bus, out_lane, in_lane):
        self._bus = bus
        self._out = out_lane
        self._in = in_lane

    def send(self, frame, timeout_ms=200):
        with self._bus.lock:
            self._out.append(frame)

    def receive(self, max_frames=16, timeout_ms=100):
        import time
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            with self._bus.lock:
                if self._in:
                    out = []
                    while self._in and len(out) < max_frames:
                        out.append(self._in.popleft())
                    return out
            if time.monotonic() >= deadline:
                return []
            time.sleep(0.0005)

    def clear_rx(self):
        with self._bus.lock:
            self._in.clear()


class _EcuChannel(BusChannel):
    """The ECU's endpoint, which also watches for the raw stage-1 power-up
    frame (extended id 0xFFFFE, FF 86 00...). That frame is not ISO-TP and is
    not addressed to 0x7E0, so the ISO-TP link would just drop it; we pick it
    off here and tell the ECU it has been "caught" at power-up."""

    def __init__(self, bus, out_lane, in_lane, on_stage1):
        super().__init__(bus, out_lane, in_lane)
        self._on_stage1 = on_stage1

    def receive(self, max_frames=16, timeout_ms=100):
        frames = super().receive(max_frames, timeout_ms)
        kept = []
        for f in frames:
            if f.can_id == proto.STAGE1_EXT_ID and bytes(f.data) == proto.STAGE1_MESSAGE:
                self._on_stage1()
            else:
                kept.append(f)
        return kept


class SimEcu:
    """The simulated ECU. `start()`/`stop()` run its thread; `tester_channel()`
    gives the CanChannel the client talks through."""

    # Erase-block map (SH7058): 8 x 4 KB then 7 x 128 KB.
    FBLOCKS = (0x00000, 0x01000, 0x02000, 0x03000, 0x04000, 0x05000, 0x06000,
               0x07000, 0x08000, 0x20000, 0x40000, 0x60000, 0x80000, 0xA0000,
               0xC0000, 0xE0000, 0x100000)

    def __init__(self, image=None, cal_id="AE5L600L", ecu_id="8A12587007",
                 vin="JF1GR7E6XDG123456", cvn="1234ABCD", kernel_running=False,
                 seed_to_key=None, check_upload=True, require_jump=False,
                 hung=False, refuse_session_nrc=None,
                 eeprom=None, eeprom_size=512, eeprom_present=True,
                 read_addresses_patch=True):
        self.require_jump = require_jump    # if set, kernel answers only after the jump
        # `read_addresses_patch` models the RomRaider/MerpMod patch: when True,
        # an extended RAM-address read returns the RAM contents (seeded below);
        # when False (stock), it returns the low id byte, as the stock ECU does.
        self.read_addresses_patch = read_addresses_patch
        # External Microwire EEPROM model (for cloning). `eeprom_present=False`
        # models an untraced/absent chip so the kernel refuses K_EEPROM_*.
        self.eeprom_present = eeprom_present
        self.eeprom_size = eeprom_size
        if eeprom is None:
            self.eeprom = bytearray(b"\xFF" * eeprom_size)
        else:
            self.eeprom = bytearray(bytes(eeprom).ljust(eeprom_size, b"\xFF")[:eeprom_size])
        # `hung` models an ECU that an interrupted flash left jumping into a
        # half-written app: it answers nothing over ISO-TP until the stage-1
        # power-up frame catches it. `refuse_session_nrc`, if set, makes 0x10
        # return that negative-response code (to model the voltage/rpm/rolling
        # refusals the running app gives).
        self.hung = hung
        self.refuse_session_nrc = refuse_session_nrc
        self.image = bytearray(image if image is not None else b"\x00" * proto_flash_size())
        self.cal_id = cal_id
        self.ecu_id_bytes = bytes.fromhex(ecu_id)
        self.vin = vin.encode()
        self.cvn = bytes.fromhex(cvn)
        self.kernel_running = kernel_running
        self.ram = {}                       # RAM address -> byte, for extended reads
        # Seed plausible RAM floats so a patched ROM reads sensibly: the three
        # patch-probe cells plus the two headline extended channels.
        for addr, val in ((0xFFFF6624, 820.0), (0xFFFF6350, 86.0), (0xFFFF4130, 13.6),
                          (0xFFFF81F0, -1.5), (0xFFFF8558, 140.0)):
            self.set_ram_float(addr, val)
        self.seed = b"\x11\x22\x33\x44"
        self.unlocked = False
        # boot loader / upload state
        if seed_to_key is None:
            from nodice.platforms.subaru import seed_to_key as _s2k
            seed_to_key = _s2k
        self._seed_to_key = seed_to_key
        self._check_upload = check_upload
        self.prog_session = False
        self.kernel_ram = {}                # uploaded (encrypted) bytes by address
        self.uploaded_payload = None        # decrypted, after jump
        self.flash_enabled = False
        self._bus = _Bus()
        self._stop = threading.Event()
        self._thread = None

    def tester_channel(self):
        return BusChannel(self._bus, self._bus.to_ecu, self._bus.to_tester)

    def _ecu_channel(self):
        return _EcuChannel(self._bus, self._bus.to_tester, self._bus.to_ecu,
                           self._caught_at_powerup)

    def _caught_at_powerup(self):
        # The stage-1 frame landed in the power-up window: the loader stays put
        # instead of jumping into the broken app, so it answers stage-2 again.
        self.hung = False

    # -- thread --------------------------------------------------------------

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        return False

    def _run(self):
        link = IsoTpLink(self._ecu_channel(), tx_id=proto.RESP_ID, rx_id=proto.REQ_ID,
                         extended=False, padding=0x00, timeout_ms=200)
        while not self._stop.is_set():
            try:
                req = link.recv(200)
            except IsoTpError:
                continue
            reply = self._dispatch(bytes(req))
            if reply is not None:
                try:
                    link.send(reply, 1000)
                except IsoTpError:
                    pass

    # -- request handling ----------------------------------------------------

    def _dispatch(self, req):
        if not req:
            return None
        if self.hung:
            # Stuck in the half-written app: nothing answers over ISO-TP. Only
            # the raw stage-1 frame (handled in _EcuChannel) can rescue it.
            return None
        if len(req) >= 3 and req[0] == ((proto.KERNEL_COMM >> 8) & 0xFF) \
                and req[1] == (proto.KERNEL_COMM & 0xFF):
            if self.require_jump and not self.kernel_running:
                return None                 # no kernel yet: caller must upload it
            return self._kernel(req[2], req[3:])
        # Stock boot loader services (before a kernel runs).
        if req[0] == 0x10:
            return self._session(req)
        if req[0] == 0x27:
            return self._security(req)
        if req[0] == 0x34:
            return self._request_download(req)
        if req[0] == 0xB6:
            return self._transfer(req)
        if req[0] == 0x37:
            return self._transfer_exit()
        if req[0] == 0x31:
            return self._jump_to_kernel()
        # SSM / OBD (stock ECU, no kernel).
        if req[0] == proto.SSM_ECUID:
            return bytes([proto.SSM_ECUID_REPLY, 0, 0, 0]) + self.ecu_id_bytes
        if req[0] == proto.OBD_INFO:
            return self._mode09(req[1]) if len(req) >= 2 else None
        if req[0] == proto.SSM_READ_ADDR:
            return self._read_addr(req)
        return None

    # -- stock boot loader ---------------------------------------------------

    def _session(self, req):
        sub = req[1] if len(req) > 1 else 0
        if self.refuse_session_nrc is not None and sub in (0x03, 0x43):
            return bytes([0x7F, 0x10, self.refuse_session_nrc])
        if sub in (0x03, 0x43):
            return bytes([0x50, sub])
        if sub in (0x02, 0x42):
            self.prog_session = True
            return bytes([0x50, sub])
        return bytes([0x7F, 0x10, 0x12])

    def _security(self, req):
        sub = req[1] if len(req) > 1 else 0
        if sub == 0x01:
            return bytes([0x67, 0x01]) + self.seed
        if sub == 0x02:
            key = bytes(req[2:6])
            if key == self._seed_to_key(self.seed):
                self.unlocked = True
                return bytes([0x67, 0x02])
            return bytes([0x7F, 0x27, 0x35])    # invalid key
        return bytes([0x7F, 0x27, 0x12])

    def _request_download(self, req):
        if not self.unlocked:
            return bytes([0x7F, 0x34, 0x33])
        self.kernel_ram = {}
        return bytes([0x74, 0x20])

    def _transfer(self, req):
        addr = (req[1] << 16) | (req[2] << 8) | req[3]
        for i, b in enumerate(req[4:]):
            self.kernel_ram[addr + i] = b
        return bytes([0xF6])

    def _transfer_exit(self):
        return bytes([0x77])

    def _jump_to_kernel(self):
        # Reassemble the uploaded (encrypted) bytes, decrypt, check the payload
        # checksum -- exactly what a real ECU needs to accept before it runs.
        if self.kernel_ram:
            lo, hi = min(self.kernel_ram), max(self.kernel_ram)
            enc = bytes(self.kernel_ram.get(a, 0) for a in range(lo, hi + 1))
            plain = proto.decrypt_payload(enc)
            self.uploaded_payload = plain
            if self._check_upload:
                stored = int.from_bytes(plain[-4:], "big")
                if proto.kernel_payload_checksum(plain[:-4]) != stored:
                    return bytes([0x7F, 0x31, 0x31])   # bad checksum: refuse
        self.kernel_running = True
        return bytes([0x71])

    def _mode09(self, pid):
        body = {0x02: self.vin, 0x04: self.cal_id.encode(), 0x06: self.cvn}.get(pid)
        if body is None:
            return bytes([0x7F, proto.OBD_INFO, 0x12])
        return bytes([proto.OBD_INFO_REPLY, pid, 1]) + body

    def _read_addr(self, req):
        out = bytearray([proto.SSM_READ_REPLY])
        i = 2
        while i + 3 <= len(req):
            item = (req[i] << 16) | (req[i + 1] << 8) | req[i + 2]
            out.append(self._byte_for_item(item))
            i += 3
        return bytes(out)

    def _byte_for_item(self, item):
        if item >= 0xFF0000:                 # extended: a real RAM address
            if not self.read_addresses_patch:
                return item & 0xFF           # stock ROM: returns an id byte, not the value
            return self.ram.get(item, 0xFF)
        if 0x1000 <= item < 0x100000:        # a flash address (memory-mapped)
            if not self.read_addresses_patch:
                return item & 0xFF           # stock ROM won't read arbitrary addresses
            return self.image[item] if item < len(self.image) else 0xFF
        return item & 0xFF                   # standard id: deterministic stand-in

    def set_ram_float(self, addr, value):
        """Seed a big-endian IEEE float at a 32-bit RAM address (stored under the
        3-byte SSM item keys the read-addresses command uses)."""
        import struct
        base = addr & 0xFFFFFF
        for k, b in enumerate(struct.pack(">f", value)):
            self.ram[base + k] = b

    # -- kernel (read protocol) ----------------------------------------------

    def _kernel(self, sub, body):
        head = bytes([(proto.KERNEL_COMM >> 8) & 0xFF, proto.KERNEL_COMM & 0xFF, sub | 0x40])
        if sub == proto.K_ID:
            return head + b"NODICE-SIM"
        if sub == proto.K_READ_AREA:
            addr = int.from_bytes(body[0:4], "big")
            length = int.from_bytes(body[4:6], "big")
            return head + self._mem(addr, length)
        if sub == proto.K_CRC:
            import zlib
            addr = int.from_bytes(body[0:4], "big")
            length = int.from_bytes(body[4:7], "big")
            crc = zlib.crc32(self._mem(addr, length)) & 0xFFFFFFFF
            return head + crc.to_bytes(4, "big")
        if sub == proto.K_FLASH_ENABLE:
            self.flash_enabled = True
            return head + b"\x00"
        if sub == proto.K_FLASH_DISABLE:
            self.flash_enabled = False
            return head
        if sub == proto.K_ERASE:
            return head + self._erase(int.from_bytes(body[0:4], "big")).to_bytes(4, "big")
        if sub == proto.K_WRITE_BUFFER:
            addr = int.from_bytes(body[0:4], "big")
            return head + self._write(addr, bytes(body[4:])).to_bytes(4, "big")
        if sub == proto.K_EEPROM_INFO:
            if not self.eeprom_present:
                return self._refuse(sub)
            return head + b"\x01" + self.eeprom_size.to_bytes(2, "big")
        if sub == proto.K_EEPROM_READ:
            if not self.eeprom_present:
                return self._refuse(sub)
            addr = int.from_bytes(body[0:2], "big")
            length = int.from_bytes(body[2:4], "big")
            if addr + length > self.eeprom_size:
                return self._refuse(sub)
            return head + bytes(self.eeprom[addr:addr + length])
        if sub == proto.K_EEPROM_WRITE:
            if not self.eeprom_present:
                return self._refuse(sub)
            addr = int.from_bytes(body[0:2], "big")
            data = bytes(body[2:])
            if addr + len(data) > self.eeprom_size:
                return head + b"\x01"           # out of range
            self.eeprom[addr:addr + len(data)] = data
            return head + b"\x00"               # written (read-back verified)
        return self._refuse(sub)

    def _refuse(self, sub):
        return bytes([(proto.KERNEL_COMM >> 8) & 0xFF, proto.KERNEL_COMM & 0xFF, sub])

    # -- flash model (erase -> 0xFF; write can only clear bits) --------------

    def _erase(self, addr):
        if not self.flash_enabled:
            return 0x10
        if addr not in self.FBLOCKS[:-1]:
            return 0x11
        nxt = self.FBLOCKS[self.FBLOCKS.index(addr) + 1]
        for a in range(addr, nxt):
            self.image[a] = 0xFF
        return 0

    def _write(self, addr, data):
        if not self.flash_enabled:
            return 0x20
        if (addr & 0x7F) or (len(data) & 0x7F):
            return 0x21
        if addr + len(data) > len(self.image):
            return 0x22
        for i, b in enumerate(data):
            if (self.image[addr + i] & b) != b:     # a bit needs setting: not erased
                return 0x23
            self.image[addr + i] = b
        return 0

    def _mem(self, addr, length):
        if addr < len(self.image):
            return bytes(self.image[addr:addr + length]).ljust(length, b"\xFF")
        return b"\xFF" * length


def proto_flash_size():
    from nodice.platforms import subaru
    return subaru.FLASH_SIZE
