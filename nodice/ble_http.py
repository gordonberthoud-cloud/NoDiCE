"""The WiCAN Pro's web API over Bluetooth Low Energy.

The WiCAN Pro (firmware 6) answers the same requests over Bluetooth as over
Wi-Fi: they travel as small frames through one pair of characteristics.
`Tunnel` speaks that framing and knows nothing about Bluetooth itself, so it
can be tested without any; `BleLink` connects it to a real adapter with the
`bleak` package, on a thread of its own.

Written from MeatPi's protocol description (version 2). Never tried on a real
WiCAN Pro.
"""

import asyncio
import json
import struct
import threading

SERVICE = "0000fff0-0000-1000-8000-00805f9b34fb"
OUT = "0000fff3-0000-1000-8000-00805f9b34fb"     # WiCAN to PC
IN = "0000fff4-0000-1000-8000-00805f9b34fb"      # PC to WiCAN
# Two more pairs, used by wican_j2534.py. {name: (WiCAN to PC, PC to WiCAN)}
STREAMS = {"j2534": ("0000fff5-0000-1000-8000-00805f9b34fb", "0000fff6-0000-1000-8000-00805f9b34fb"),
           "chip": ("0000fff1-0000-1000-8000-00805f9b34fb", "0000fff2-0000-1000-8000-00805f9b34fb")}
NAME_PREFIX = "WiC_"

MAGIC, VERSION = 0x57, 0x02
T_REQ, T_REQ_BODY, T_RSP, T_RSP_BODY, T_ABORT, T_CREDIT = 1, 2, 3, 4, 5, 6
LAST = 0x01
MAX_PAYLOAD = 4096
MAX_WRITE = 490            # bytes in one Bluetooth write, at most
WINDOW = 16 * 1024         # body bytes that may be on their way, both directions
CREDIT_STEP = 4096         # how often we confirm what we received
SILENCE_S = 40.0           # the WiCAN gives up after 30 s itself


class LinkError(Exception):
    """The connection to the WiCAN failed or dropped. Trying again may work."""


class PairingNeeded(LinkError):
    """Windows and the WiCAN aren't paired (or the pairing is out of date)."""


def frame(kind, flags, seq, payload=b""):
    return struct.pack("<BBBBHH", MAGIC, VERSION, kind, flags, seq, len(payload)) + payload


class Deframer:
    """Bytes in, whole (kind, flags, seq, payload) frames out."""

    def __init__(self):
        self._buf = bytearray()

    def feed(self, chunk):
        buf, out = self._buf, []
        buf += chunk
        while len(buf) >= 8:
            magic, version, kind, flags, seq, n = struct.unpack_from("<BBBBHH", buf)
            if magic != MAGIC or version != VERSION or n > MAX_PAYLOAD:
                del buf[0]                      # stray byte: look for the next frame
                continue
            if len(buf) < 8 + n:
                break
            out.append((kind, flags, seq, bytes(buf[8:8 + n])))
            del buf[:8 + n]
        return out


class Tunnel:
    """One request at a time over a byte pipe.

    `write(chunk)` is a coroutine that sends at most `unit` bytes. Whatever the
    WiCAN sends goes into feed(); lost() says the connection is gone.
    """

    def __init__(self, write, unit=MAX_WRITE, silence=SILENCE_S):
        self._write, self._unit, self._silence = write, unit, silence
        self._in = Deframer()
        self._frames = asyncio.Queue()
        self._seq = 0

    def feed(self, chunk):
        for f in self._in.feed(chunk):
            self._frames.put_nowait(f)

    def lost(self):
        self._frames.put_nowait(None)

    async def _send(self, data):
        for i in range(0, len(data), self._unit):
            await self._write(data[i:i + self._unit])

    async def _next(self, seq):
        while True:
            try:
                f = await asyncio.wait_for(self._frames.get(), self._silence)
            except asyncio.TimeoutError:
                raise LinkError("the WiCAN stopped answering") from None
            if f is None:
                self._frames.put_nowait(None)       # stays lost
                raise LinkError("the Bluetooth connection dropped")
            if f[2] == seq:
                return f

    async def request(self, method, path, body=b"", ctype="", on_sent=None):
        """Returns (HTTP status, body bytes)."""
        self._seq = seq = self._seq % 0xFFFF + 1
        head = json.dumps({"m": method, "p": path, "ct": ctype, "len": len(body)}, separators=(",", ":"))
        await self._send(frame(T_REQ, 0, seq, head.encode("ascii")))
        rsp = await self._send_body(seq, body, on_sent) if body else None
        while rsp is None:
            kind, _flags, _seq, payload = await self._next(seq)
            if kind == T_RSP:
                rsp = payload
        try:
            head = json.loads(rsp)
            status = int(head["s"])
        except (ValueError, KeyError, TypeError):
            raise LinkError("the WiCAN sent an answer NoDiCE can't read") from None
        out = await self._receive_body(seq)
        if head.get("err") in ("hole", "short", "timeout", "aborted"):
            raise LinkError("part of the data got lost on the way to the WiCAN")
        if head.get("err"):
            return status, json.dumps({"error": head["err"]}).encode("ascii")
        want = head.get("len", -1)
        if isinstance(want, int) and want >= 0 and len(out) != want:
            raise LinkError("part of the WiCAN's answer got lost")
        return status, out

    async def _send_body(self, seq, body, on_sent):
        """Send the body, never more than WINDOW ahead of what the WiCAN has
        confirmed. Returns the answer's head if it comes early (a refusal)."""
        accepted = sent = 0
        for n, i in enumerate(range(0, len(body), MAX_PAYLOAD)):
            piece = body[i:i + MAX_PAYLOAD]
            while True:
                full = sent + len(piece) - accepted > WINDOW
                if full:
                    kind, _flags, _seq, payload = await self._next(seq)
                elif self._frames.empty():
                    break
                else:
                    f = self._frames.get_nowait()
                    if f is None:
                        self.lost()
                        raise LinkError("the Bluetooth connection dropped")
                    kind, _flags, got, payload = f
                    if got != seq:
                        continue
                if kind == T_RSP:
                    return payload
                if kind == T_CREDIT and len(payload) == 4:
                    accepted = max(accepted, struct.unpack("<I", payload)[0])
                    if on_sent:
                        on_sent(min(accepted, len(body)))
            last = LAST if i + len(piece) >= len(body) else 0
            await self._send(frame(T_REQ_BODY, (n & 15) << 4 | last, seq, piece))
            sent += len(piece)
        return None

    async def _receive_body(self, seq):
        out, expect, paid = bytearray(), 0, 0
        while True:
            kind, flags, _seq, payload = await self._next(seq)
            if kind != T_RSP_BODY:
                continue
            if flags >> 4 != expect:
                await self._send(frame(T_ABORT, 0, seq))
                raise LinkError("part of the WiCAN's answer got lost")
            expect = (expect + 1) & 15
            out += payload
            if flags & LAST:
                return bytes(out)
            if len(out) - paid >= CREDIT_STEP:
                paid = len(out)
                await self._send(frame(T_CREDIT, 0, seq, struct.pack("<I", paid)))


def available():
    """True when this PC has what Bluetooth needs (not whether it's switched on)."""
    try:
        import bleak  # noqa: F401
    except Exception:  # noqa: BLE001 - a broken install must not stop NoDiCE
        return False
    return True


def check_windows_parts():
    """True when every part of Windows' Bluetooth and serial ports that we use loads."""
    try:
        import bleak.backends.winrt.client  # noqa: F401
        import bleak.backends.winrt.scanner  # noqa: F401
        import serial.tools.list_ports_windows  # noqa: F401
    except Exception:  # noqa: BLE001 - the answer is just "no"
        return False
    return True


async def _discover(seconds):
    from bleak import BleakScanner
    return [(device, adv.local_name or device.name or "", [str(u).lower() for u in adv.service_uuids or ()])
            for device, adv in (await BleakScanner.discover(timeout=seconds, return_adv=True)).values()]


def wican_id(name):
    """The device id in a WiCAN's Bluetooth name, or None if it isn't one's."""
    return name[len(NAME_PREFIX):].lower() if name.startswith(NAME_PREFIX) else None


async def _scan(seconds):
    return {wican_id(name): device for device, name, _uuids in await _discover(seconds) if wican_id(name)}


def nearby(seconds=5.0):
    """Everything in Bluetooth range: [(address, name, [service uuids it tells])]."""
    try:
        return [(device.address, name, uuids) for device, name, uuids in asyncio.run(_discover(seconds))]
    except Exception as exc:  # noqa: BLE001 - bleak and Windows raise many kinds
        raise LinkError(f"Bluetooth isn't available on this PC ({exc or type(exc).__name__})") from exc


class BleLink:
    """The WiCAN with this device id, over Bluetooth. Connects when needed."""

    where = "Bluetooth"

    def __init__(self, device_id):
        self.device_id = device_id.lower()
        self._client = self._tunnel = None
        self._streams = []
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def request(self, method, path, body=b"", ctype="", on_sent=None):
        return self._call(self._request(method, path, body, ctype, on_sent))

    def stream(self, name, on_data, on_lost, _port=None):
        """Open one of the STREAMS on the same connection. on_data(bytes) and
        on_lost(why) are called on the Bluetooth thread."""
        return self._call(self._open_stream(name, on_data, on_lost))

    async def _open_stream(self, name, on_data, on_lost):
        if self._tunnel is None:
            await self._connect()
        client, (out, into) = self._client, STREAMS[name]
        pipe = client.services.get_characteristic(into)
        if pipe is None or client.services.get_characteristic(out) is None:
            raise LinkError("this WiCAN doesn't offer that over Bluetooth")
        await client.start_notify(out, lambda _c, data: on_data(bytes(data)))
        stream = BleStream(self, client, pipe, out, on_lost)
        self._streams.append(stream)
        return stream

    def close(self):
        if self._loop.is_closed():
            return
        try:
            self._call(self._disconnect())
        except LinkError:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)
        if not self._thread.is_alive():
            self._loop.close()

    def _call(self, coro):
        try:
            return asyncio.run_coroutine_threadsafe(coro, self._loop).result()
        except LinkError:
            raise
        except Exception as exc:  # noqa: BLE001 - bleak and Windows raise many kinds
            raise LinkError(f"Bluetooth: {exc or type(exc).__name__}") from exc

    async def _request(self, *args):
        if self._tunnel is None:
            await self._connect()
        try:
            return await self._tunnel.request(*args)
        except BaseException:
            await self._disconnect()        # start clean next time
            raise

    async def _connect(self):
        from bleak import BleakClient
        device = (await _scan(4.0)).get(self.device_id)
        if device is None:
            raise LinkError("the WiCAN isn't in Bluetooth range (or another device is connected to it)")
        client = BleakClient(device, disconnected_callback=lambda _c: self._dropped(client), timeout=20.0,
                             # What the WiCAN offers changes with its settings: don't let Windows remember it.
                             winrt={"use_cached_services": False})
        await client.connect()
        self._client = client
        try:
            pipe = client.services.get_characteristic(IN)
            if pipe is None or client.services.get_characteristic(OUT) is None:
                raise LinkError("this WiCAN doesn't offer its web API over Bluetooth: update its firmware "
                                "to 6.0.0-beta.17 or newer")
            unit = max(20, min(MAX_WRITE, pipe.max_write_without_response_size))
            tunnel = Tunnel(lambda chunk: client.write_gatt_char(pipe, chunk, response=False), unit)
            try:
                await client.start_notify(OUT, lambda _c, data: tunnel.feed(bytes(data)))
            except Exception as exc:  # noqa: BLE001 - Windows words a missing pairing in several ways
                raise PairingNeeded(f"Windows isn't paired with this WiCAN yet ({exc})") from exc
            self._tunnel = tunnel
        except BaseException:
            await self._disconnect()
            raise

    def _dropped(self, client):
        if client is self._client:
            if self._tunnel is not None:
                self._tunnel.lost()
            self._end_streams()

    def _end_streams(self):
        streams, self._streams = self._streams, []
        for s in streams:
            s.on_lost("the Bluetooth connection dropped")

    async def _disconnect(self):
        client, self._client, self._tunnel = self._client, None, None
        self._end_streams()
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001 - it's gone either way
                pass


class BleStream:
    """Bytes both ways through one pair of characteristics."""

    def __init__(self, link, client, pipe, out, on_lost):
        self._link, self._client, self._pipe, self._out, self.on_lost = link, client, pipe, out, on_lost
        self._unit = max(20, min(MAX_WRITE, pipe.max_write_without_response_size))
        self._confirmed = "write-without-response" not in pipe.properties

    def send(self, data):
        self._link._call(self._send(data))

    async def _send(self, data):
        if self not in self._link._streams:
            raise LinkError("the Bluetooth connection dropped")
        for i in range(0, len(data), self._unit):
            await self._client.write_gatt_char(self._pipe, data[i:i + self._unit], response=self._confirmed)

    def close(self):
        async def end():
            if self in self._link._streams:
                self._link._streams.remove(self)
                await self._client.stop_notify(self._out)
        try:
            self._link._call(end())
        except LinkError:
            pass
