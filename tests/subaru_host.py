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


class SimEcu:
    """The simulated ECU. `start()`/`stop()` run its thread; `tester_channel()`
    gives the CanChannel the client talks through."""

    def __init__(self, image=None, cal_id="AE5L600L", ecu_id="8A12587007",
                 vin="JF1GR7E6XDG123456", cvn="1234ABCD", kernel_running=False):
        self.image = bytearray(image if image is not None else b"\x00" * proto_flash_size())
        self.cal_id = cal_id
        self.ecu_id_bytes = bytes.fromhex(ecu_id)
        self.vin = vin.encode()
        self.cvn = bytes.fromhex(cvn)
        self.kernel_running = kernel_running
        self.ram = {}                       # RAM address -> byte, for extended reads
        self.seed = b"\x11\x22\x33\x44"
        self.unlocked = False
        self._bus = _Bus()
        self._stop = threading.Event()
        self._thread = None

    def tester_channel(self):
        return BusChannel(self._bus, self._bus.to_ecu, self._bus.to_tester)

    def _ecu_channel(self):
        return BusChannel(self._bus, self._bus.to_tester, self._bus.to_ecu)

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
        if req[0] == proto.SSM_ECUID:
            return bytes([proto.SSM_ECUID_REPLY, 0, 0, 0]) + self.ecu_id_bytes
        if req[0] == proto.OBD_INFO:
            return self._mode09(req[1]) if len(req) >= 2 else None
        if req[0] == proto.SSM_READ_ADDR:
            return self._read_addr(req)
        if len(req) >= 3 and req[0] == ((proto.KERNEL_COMM >> 8) & 0xFF) \
                and req[1] == (proto.KERNEL_COMM & 0xFF):
            return self._kernel(req[2], req[3:])
        return None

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
            return self.ram.get(item, (item & 0xFF))
        return item & 0xFF                   # standard id: deterministic stand-in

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
        return bytes([(proto.KERNEL_COMM >> 8) & 0xFF, proto.KERNEL_COMM & 0xFF, sub])  # refuse

    def _mem(self, addr, length):
        if addr < len(self.image):
            return bytes(self.image[addr:addr + length]).ljust(length, b"\xFF")
        return b"\xFF" * length


def proto_flash_size():
    from nodice.platforms import subaru
    return subaru.FLASH_SIZE
