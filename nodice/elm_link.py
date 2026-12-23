"""OBD2 adapters that understand ELM327 commands (Veepeak, vLinker, OBDLink and
many more): finding them and getting their command line.

Over Bluetooth (there are two kinds, an adapter may have either or both) or USB:

* Low Energy: no pairing. Every maker picked its own numbers for "text out"
  and "text in", so `pairs()` puts the known ones first and then tries
  whatever else could be it.
* Classic: paired once in Windows' Bluetooth settings, then a serial port.
* USB: a serial port. Windows only knows the chip in the cable, not the maker.

What the adapter is told is in elm_j2534.py, what it can do in elm_test.py.
"""

import ctypes
import socket
import sys
import threading
from dataclasses import dataclass, field

from . import ble_http, wican_link
from .ble_http import LinkError
from .wican_link import TcpStream

BASE = "0000{}-0000-1000-8000-00805f9b34fb"
# {service: (adapter to PC, PC to adapter)}
SERVICES = {
    BASE.format("fff0"): (BASE.format("fff1"), BASE.format("fff2")),     # Veepeak, OBDLink CX, most others
    BASE.format("ffe0"): (BASE.format("ffe1"), BASE.format("ffe1")),
    BASE.format("18f0"): (BASE.format("2af0"), BASE.format("2af1")),
    "e7810a71-73ae-499d-8c15-faa9aef0c3f2": ("bef8d6c9-9c21-4c9e-b632-bd58c1009f9f",) * 2,      # Vgate
}
# Services every kind of device has: never a command line.
COMMON = {BASE.format(n) for n in ("1800", "1801", "180a", "180f")}
NAMES = ("obd", "elm", "veepeak", "vlink", "v-link", "vgate", "icar", "konnwei", "kw90", "carista", "lelink",
         "scantool", "viecar", "thinkcar", "carly", "unicarscan")


def looks_like_obd(name, uuids=()):
    return any(word in name.lower() for word in NAMES) or any(u in SERVICES for u in uuids)


@dataclass(frozen=True)
class ElmAdapter:
    """One of these adapters, as listed on the Connection page."""
    kind: str                # "elm-ble" | "elm-classic" | "elm-usb"
    address: str             # "AA:BB:CC:DD:EE:FF", or "COM3"
    title: str               # the name it goes by
    count_answers: bool = field(default=False, compare=False)     # see ElmBus: these two
    body_bus: bool = field(default=False, compare=False)          # come from its test
    serial: str = field(default="", compare=False)                # a USB cable's own number, if it has one

    small_pieces = True      # what it can take in at once has to be found out: see FastLoader.read()

    @property
    def label(self):
        if self.kind == "elm-usb":
            return f"{self.title} on {self.address}"
        how = "Bluetooth" if self.kind == "elm-ble" else "Bluetooth, paired"
        return f"{self.title} {self.address[-5:].replace(':', '')} ({how})"

    name = label

    @property
    def key(self):
        """What its test result is kept by. (Another cable may be on COM3 tomorrow.)"""
        return self.serial or self.address

    @property
    def hears_body_bus(self):
        return self.body_bus

    @property
    def function_library(self):
        """Where a wired adapter has its driver: j2534.shared opens this one with library()."""
        return self

    def library(self):
        from .elm_j2534 import ElmLibrary
        return ElmLibrary(self)

    def open(self):
        return {"elm-ble": ElmBle, "elm-classic": ElmClassic, "elm-usb": ElmUsb}[self.kind](self.address)

    def saved(self):
        return {"kind": self.kind, "address": self.address, "title": self.title}

    @classmethod
    def from_saved(cls, d):
        try:
            if d["kind"] in ("elm-ble", "elm-classic") and d["address"]:
                return cls(d["kind"], str(d["address"]), str(d["title"]))
        except (KeyError, TypeError):
            pass
        return None


def from_saved(d):
    """The wireless adapter of either sort that saved() described, or None."""
    return ElmAdapter.from_saved(d) or wican_link.WirelessAdapter.from_saved(d)


def find(known=(), seconds=5.0):
    """Look for wireless adapters: WiCANs first, then the rest.

    Returns (list of adapters, note): the note says why Bluetooth couldn't be
    searched, or is ""."""
    near, note = [], ""
    if ble_http.available():
        try:
            near = ble_http.nearby(seconds)
        except LinkError as exc:
            note = str(exc)
    else:
        note = "Bluetooth support isn't part of this copy of NoDiCE"
    wicans = wican_link.find(known, near)
    found = [("elm-ble", *d) for d in near if ble_http.wican_id(d[1]) is None and d[1].strip()]
    found += [("elm-classic", address, name, ()) for address, name in paired() if not name.startswith("WiC_")]
    sure = [f for f in found if looks_like_obd(f[2], f[3])]
    if not sure and not wicans:
        sure = found            # nothing by a known name: show them all, the user knows which one it is
    return wicans + [ElmAdapter(kind, address, name.strip()) for kind, address, name, _u in sure], note


# ---- Low Energy ------------------------------------------------------------------

def pairs(services):
    """[(out, in)]: the characteristics that may be the command line, best guess first.
    `services` is bleak's: each with .uuid and .characteristics (.uuid, .properties)."""
    known, others = [], []
    for service in services:
        chars = {ch.uuid.lower(): ch for ch in service.characteristics}
        out, into = SERVICES.get(service.uuid.lower(), (None, None))
        if out in chars and into in chars:
            known.append((chars[out], chars[into]))
        elif service.uuid.lower() not in COMMON:
            tells = [ch for ch in chars.values() if {"notify", "indicate"} & set(ch.properties)]
            takes = [ch for ch in chars.values() if {"write", "write-without-response"} & set(ch.properties)]
            others += [(a, b) for a in tells for b in takes]
    return known + others


class ElmBle(ble_http.BleLink):
    """An adapter over Bluetooth Low Energy. Connects when needed."""

    MAX_PAIRS = 6

    def open_streams(self, on_data, on_lost):
        """Yields one stream after the other that could be the command line; the
        one before is closed. The caller stops at the one that answers."""
        for pair in self._call(self._pairs()):
            try:
                stream = self._call(self._listen(pair, on_data, on_lost))
            except LinkError as exc:
                self.refused = exc
                continue
            yield stream
            stream.close()

    async def _pairs(self):
        if self._client is None:
            await self._connect()
        return pairs(self._client.services)[:self.MAX_PAIRS]

    async def _listen(self, pair, on_data, on_lost):
        out, into = pair
        await self._client.start_notify(out, lambda _c, data: on_data(bytes(data)))
        stream = ble_http.BleStream(self, self._client, into, out, on_lost)
        self._streams.append(stream)
        return stream

    async def _connect(self):
        from bleak import BleakClient, BleakScanner
        device = await BleakScanner.find_device_by_address(self.device_id.upper(), timeout=10.0)
        if device is None:
            raise LinkError("it isn't in Bluetooth range, or a phone is connected to it. Is it plugged in?")
        client = BleakClient(device, disconnected_callback=lambda _c: self._dropped(client), timeout=20.0)
        await client.connect()
        self._client = client


# ---- Classic -----------------------------------------------------------------------

class _Guid(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]


class _BtAddress(ctypes.Structure):
    """SOCKADDR_BTH"""
    _pack_ = 1
    _fields_ = [("family", ctypes.c_uint16), ("address", ctypes.c_uint64), ("service", _Guid), ("port", ctypes.c_uint32)]


class _SystemTime(ctypes.Structure):
    _fields_ = [("words", ctypes.c_uint16 * 8)]


class _BtSearch(ctypes.Structure):
    """BLUETOOTH_DEVICE_SEARCH_PARAMS"""
    _fields_ = [("size", ctypes.c_uint32), ("authenticated", ctypes.c_int), ("remembered", ctypes.c_int),
                ("unknown", ctypes.c_int), ("connected", ctypes.c_int), ("inquire", ctypes.c_int),
                ("multiplier", ctypes.c_ubyte), ("radio", ctypes.c_void_p)]


class _BtDevice(ctypes.Structure):
    """BLUETOOTH_DEVICE_INFO"""
    _fields_ = [("size", ctypes.c_uint32), ("address", ctypes.c_uint64), ("device_class", ctypes.c_uint32),
                ("connected", ctypes.c_int), ("remembered", ctypes.c_int), ("authenticated", ctypes.c_int),
                ("seen", _SystemTime), ("used", _SystemTime), ("name", ctypes.c_wchar * 248)]


SERIAL_PORT = _Guid(0x1101, 0x0000, 0x1000, (ctypes.c_ubyte * 8)(0x80, 0, 0, 0x80, 0x5F, 0x9B, 0x34, 0xFB))


def paired():
    """[(address, name)] of the Classic devices paired in Windows."""
    if sys.platform != "win32":
        return []
    try:
        bt = ctypes.WinDLL("bthprops.cpl")
        first, following, end = (bt.BluetoothFindFirstDevice, bt.BluetoothFindNextDevice, bt.BluetoothFindDeviceClose)
        first.restype = ctypes.c_void_p
        first.argtypes = [ctypes.POINTER(_BtSearch), ctypes.POINTER(_BtDevice)]
        following.argtypes = [ctypes.c_void_p, ctypes.POINTER(_BtDevice)]
        end.argtypes = [ctypes.c_void_p]
        search = _BtSearch(size=ctypes.sizeof(_BtSearch), authenticated=1)
        device = _BtDevice(size=ctypes.sizeof(_BtDevice))
        out, handle = [], first(ctypes.byref(search), ctypes.byref(device))
        more = bool(handle)
        while more:
            raw = f"{device.address:012X}"
            out.append((":".join(raw[i:i + 2] for i in range(0, 12, 2)), device.name))
            more = bool(following(handle, ctypes.byref(device)))
        if handle:
            end(handle)
        return out
    except (OSError, AttributeError):          # no Bluetooth on this PC
        return []


class ClassicStream(TcpStream):
    """The serial port of a paired adapter."""

    WHERE = "Bluetooth"
    CLOSED = "the Bluetooth connection dropped"

    def _dial(self, host, _port):
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        # Windows looks up the port's number itself, which Python's connect() can't ask for.
        winsock = ctypes.WinDLL("ws2_32", use_last_error=True)
        winsock.connect.argtypes = [ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int]
        to = _BtAddress(socket.AF_BLUETOOTH, int(host.replace(":", ""), 16), SERIAL_PORT, 0)
        if winsock.connect(sock.fileno(), ctypes.byref(to), ctypes.sizeof(to)):
            why = ctypes.get_last_error()
            sock.close()
            raise OSError(why, ctypes.FormatError(why).strip())
        return sock


class ElmClassic:
    """An adapter over Classic Bluetooth, paired in Windows."""

    def __init__(self, address):
        self.address = address

    def open_streams(self, on_data, on_lost):
        try:
            stream = ClassicStream(self.address, None, on_data, on_lost)
        except OSError as exc:
            raise LinkError("it doesn't answer. Is it plugged in, and no phone connected to it? "
                            f"({exc.strerror or exc})") from exc
        yield stream
        stream.close()

    def close(self):
        pass


# ---- USB -----------------------------------------------------------------------------

# The serial chips in these cables, by USB maker number: FTDI, WCH, Silicon Labs, Prolific.
USB_CHIPS = {0x0403, 0x1A86, 0x10C4, 0x067B}


def usb_adapters():
    """The USB serial ports that may be one of these adapters."""
    try:
        from serial.tools import list_ports
        ports = list_ports.comports()
    except Exception:  # noqa: BLE001 - not on this PC: then there are none
        return []
    return [ElmAdapter("elm-usb", p.device, "USB OBD2 adapter", serial=p.serial_number or "")
            for p in sorted(ports, key=lambda p: p.device) if p.vid in USB_CHIPS]


class SerialStream:
    """A serial port at one speed, with a thread that reads it."""

    def __init__(self, port, speed, on_data, on_lost):
        import serial
        try:
            self._port = serial.Serial(port, speed, timeout=0.2, write_timeout=5)
        except (OSError, ValueError) as exc:                 # (SerialException is an OSError)
            raise LinkError(f"{port} can't be opened. Is another program using the adapter? ({exc})") from exc
        self._closed = False
        self._on_data, self._on_lost = on_data, on_lost
        if sys.platform == "win32":
            self._no_waiting()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _no_waiting(self):
        """An FTDI chip keeps short answers back for 16 ms, unless they end in a
        character it was told to watch for: ">", which ends every answer here."""
        from serial import win32
        state, handle = win32.DCB(), self._port._port_handle
        if win32.GetCommState(handle, ctypes.byref(state)):
            state.EvtChar = b">"
            win32.SetCommState(handle, ctypes.byref(state))
            win32.SetCommMask(handle, win32.EV_ERR | win32.EV_RXFLAG)

    def _read(self):
        try:
            while not self._closed:
                data = self._port.read(self._port.in_waiting or 1)
                if data and not self._closed:
                    self._on_data(data)
        except Exception as exc:  # noqa: BLE001 - pulled out: every system says it its own way
            if not self._closed:
                self._on_lost(f"the USB connection dropped ({exc or type(exc).__name__})")

    def send(self, data):
        try:
            self._port.write(data)
        except (OSError, ValueError) as exc:
            raise LinkError(f"the USB connection dropped ({exc or type(exc).__name__})") from exc

    def close(self):
        self._closed = True
        if threading.current_thread() is not self._thread:
            self._thread.join(1)
        self._port.close()


class ElmUsb:
    """An adapter on a USB cable. Its speed is found by trying the usual ones."""

    SPEEDS = (115200, 38400)
    ANSWER_S = 2.5            # restarting takes about a second; a wrong speed gives no answer at all

    def __init__(self, port):
        self.port, self._stream = port, None
        self.refused = None

    def open_streams(self, on_data, on_lost):
        for speed in self.SPEEDS:
            self._stream = SerialStream(self.port, speed, on_data, on_lost)
            yield self._stream
            self._stream.close()

    def close(self):
        if self._stream is not None:
            self._stream.close()
            self._stream = None
