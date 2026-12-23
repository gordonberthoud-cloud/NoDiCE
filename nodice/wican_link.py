"""Talking to a WiCAN Pro from the PC, over Bluetooth or Wi-Fi.

The WiCAN does the flashing on its own (see wican.py and the script in
data/wican). What is left for the PC: find it, check that it's set up for
this, put the job on its memory card, start the script and show how it's
going. If the connection drops, the WiCAN carries on and the PC picks up
where it is.

Written from MeatPi's description of the web API of firmware 6
(6.0.0-beta.17 or newer). Never tried on a real WiCAN Pro.
"""

import base64
import hashlib
import http.client
import json
import os
import socket
import struct
import threading
import time
from dataclasses import dataclass

from . import ble_http, wican
from . import fastloader as fl
from .ble_http import LinkError, PairingNeeded  # noqa: F401 - used through this module
from .protocols.d2 import messages

FOLDER = "/sd/nodice"
SCRIPT = FOLDER + "/p1_me9_flash.be"
JOB = FOLDER + "/job"
LOGIN = "/api/auth/login"
STAMP = FOLDER + "/job.id"             # says which job is complete on the card
ACCESS_POINT = "192.168.0.10"          # the WiCAN's address on its own Wi-Fi
MIN_RUNTIME_MS = 3600000               # reading and logging take longer than its 10 s default
READ_SCRIPT = FOLDER + "/p1_me9_read.be"   # the same script; its own copy, so a flash job stays complete
READ_JOB = FOLDER + "/readjob"
READ_OUT = FOLDER + "/read"
WAKE = "FF C8 00 00 00 00 00 00"
WAKE_SCRIPT = "/data/scripts/nodice_wake.be"   # what the rule below runs
STOP_READING = "7A 36 00 00 00 00 00 00"   # NoDiCE's loader ignores a wake-up in the middle of a read
READ_MS = 55 * 60 * 1000               # a script may run for an hour: it ends at a good moment before that
AWAKE_S = 2 * 3600                     # long enough to send a file and flash it twice
NEEDS_FIRMWARE = "This WiCAN's firmware can't flash an ECU: update it to 6.0.0-beta.17 or newer."

# After a job the car has to wake up even if this PC is gone. So the WiCAN looks
# every 10 seconds whether there is something to wake (data/wican/nodice_wake.be).
TIMER = {"name": "nodice", "period_s": 10}
RULE = {"name": "NoDiCE wake", "on": "timer.tick", "match": {"timer": "nodice"},
        "do": "script.run", "with": {"name": "nodice_wake"}}


# The WiCAN keeps its second CAN chip for whoever typed to it, up to 10 s after
# the last command. When that was us (wican_j2534.py), wait before a job of its own.
CHIP_HOLD_S = 11.0
chip_free_at = {}                      # {device id: time.monotonic()}


# The admin passwords typed in since NoDiCE started: {WirelessAdapter: password}.
PASSWORDS = {}


def _has(entry):
    return lambda have: any(all(h.get(k) == v for k, v in entry.items()) and h.get("enabled") is not False
                            for h in have or [])


def _with(entry):
    return lambda have: [h for h in have or [] if h.get("name") != entry["name"]] + [entry]


# What the script needs: {settings page: {key: (is it right?, value to set, in words)}}.
# A function as value gets the value that is there now: the user's own rules stay.
SETTINGS = {
    "script_engine": {
        "enabled": (lambda v: v is True, True, "Script engine: on"),
        "allow_reflash": (lambda v: v is True, True, "Allow ECU flashing: on"),
        "max_runtime_ms": (lambda v: isinstance(v, int) and v >= MIN_RUNTIME_MS, MIN_RUNTIME_MS,
                           "Longest script run: 1 hour"),
    },
    "can_manager": {
        "enabled": (lambda v: v is True, True, "CAN: on"),
        "baud": (),                      # filled in by Wican._settings()
        "silent": (lambda v: not v, False, "CAN listen-only: off"),
    },
    "event_manager": {
        "enabled": (lambda v: v is True, True, "Rules: on"),
        "timers": (_has(TIMER), _with(TIMER), "A 10 second timer for the rule below"),
        "rules": (_has(RULE), _with(RULE), "A rule that wakes the car after a job, also when this PC is gone"),
    },
    "j2534_server": {
        "enabled": (lambda v: v is True, True, "J2534 adapter: on, for everything besides reading, flashing and logging"),
    },
}
OVER_LAN = (lambda v: v is True, True, "J2534 adapter over your home Wi-Fi: on. Anything on that network can then "
                                       "reach the car through the WiCAN")


def _speed(kbit):
    return lambda v: v == kbit, kbit, f"CAN speed: {kbit} kbit/s"

PHASES = {
    "check the file": "Checking the file on the memory card",
    "start the bootloader": "Starting the ECU's bootloader",
    "send the loader": "Sending the loader to the ECU",
    "compare": "Comparing the ECU with the file",
    "read": "Reading the ECU to the memory card",
    "erase": "Erasing (this can take a minute or two)",
    "write": "Writing",
    "verify": "Checking every block",
    "finish": "Finishing",
}


class WicanError(Exception):
    """The WiCAN said no, or something about it isn't right."""


class PasswordNeeded(WicanError):
    """The WiCAN has an admin password and wants it."""


class WifiLink:
    """The WiCAN at this address, over Wi-Fi."""

    where = "Wi-Fi"

    def __init__(self, host, timeout=40.0):
        self.host, self.timeout = host, timeout
        self._cookie = None

    def request(self, method, path, body=b"", ctype="", on_sent=None):
        headers = {"Content-Length": str(len(body))}
        if ctype:
            headers["Content-Type"] = ctype
        if self._cookie:
            headers["Cookie"] = self._cookie
        host, _, port = self.host.partition(":")
        conn = http.client.HTTPConnection(host, int(port or 80), timeout=self.timeout)
        try:
            conn.putrequest(method, path)
            for k, v in headers.items():
                conn.putheader(k, v)
            conn.endheaders()
            for i in range(0, len(body), 16384):
                conn.send(body[i:i + 16384])
                if on_sent:
                    on_sent(min(i + 16384, len(body)))
            rsp = conn.getresponse()
            cookie = rsp.getheader("Set-Cookie")
            if cookie and cookie.startswith("wican_session="):
                self._cookie = cookie.split(";")[0]
            return rsp.status, rsp.read()
        except (OSError, http.client.HTTPException) as exc:
            raise LinkError(f"no answer from the WiCAN over Wi-Fi ({exc or type(exc).__name__})") from exc
        finally:
            conn.close()

    def close(self):
        pass

    @property
    def over_lan(self):
        """True when the WiCAN is reached through another network than its own."""
        try:
            return socket.gethostbyname(self.host.partition(":")[0]) != ACCESS_POINT
        except OSError:
            return True

    def stream(self, name, on_data, on_lost, port=None):
        """Open a stream of bytes both ways: "j2534" or "chip" (the second CAN
        chip's command line). on_data(bytes) and on_lost(why) are called on a
        thread of the stream's own."""
        host, _, web = self.host.partition(":")
        try:
            if name == "j2534":
                return TcpStream(host, port, on_data, on_lost)
            return WebSocket(host, int(web or 80), "/ws/obd", self._cookie, on_data, on_lost)
        except OSError as exc:
            raise LinkError(f"no answer from the WiCAN over Wi-Fi ({exc or type(exc).__name__})") from exc


class TcpStream:
    CONNECT_S = 10.0
    WHERE = "Wi-Fi"
    CLOSED = "the WiCAN closed the connection"

    def __init__(self, host, port, on_data, on_lost):
        self._sock = self._dial(host, port)
        self._closed = False
        self._on_data, self._on_lost = on_data, on_lost
        try:
            self._begin()
        except BaseException:
            self._sock.close()
            raise
        self._sock.settimeout(None)
        threading.Thread(target=self._read, daemon=True).start()

    def _dial(self, host, port):
        sock = socket.create_connection((host, port), timeout=self.CONNECT_S)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return sock

    def _begin(self):
        """What comes before the stream itself."""

    def _read(self):
        why = self.CLOSED
        try:
            while chunk := self._sock.recv(65536):
                self._got(chunk)
        except (OSError, LinkError) as exc:
            why = str(exc) or type(exc).__name__
        if not self._closed:
            self._on_lost(why)

    def _got(self, chunk):
        self._on_data(chunk)

    def send(self, data):
        try:
            self._sock.sendall(data)
        except OSError as exc:
            raise LinkError(f"the {self.WHERE} connection dropped ({exc or type(exc).__name__})") from exc

    def close(self):
        self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()


class WebSocket(TcpStream):
    """Just enough of a WebSocket client for the WiCAN's byte channels."""

    def __init__(self, host, port, path, cookie, on_data, on_lost):
        self._head = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n"
                      + (f"Cookie: {cookie}\r\n" if cookie else "") + "\r\n").encode("ascii")
        self._buf = bytearray()
        super().__init__(host, port, on_data, on_lost)

    def _begin(self):
        self._sock.sendall(self._head)
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk or len(self._buf) > 16384:
                raise LinkError("the WiCAN didn't open its second CAN chip's channel")
            self._buf += chunk
        head, _, rest = bytes(self._buf).partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise LinkError("the WiCAN didn't open its second CAN chip's channel ("
                            + head.split(b"\r\n")[0].decode("latin-1") + ")")
        self._buf = bytearray()
        self._got(rest)

    def _got(self, chunk):
        buf = self._buf
        buf += chunk
        while len(buf) >= 2:
            n, at = buf[1] & 0x7F, 2
            if n >= 126:
                size = 2 if n == 126 else 8
                if len(buf) < 2 + size:
                    return
                n, at = int.from_bytes(buf[2:2 + size], "big"), 2 + size
            if len(buf) < at + n:
                return
            kind, payload = buf[0] & 0x0F, bytes(buf[at:at + n])
            del buf[:at + n]
            if kind <= 2:
                self._on_data(payload)
            elif kind == 8:
                raise LinkError("the WiCAN closed the connection")
            elif kind == 9:
                self._frame(10, payload)

    def _frame(self, kind, data):
        mask = os.urandom(4)
        size = bytes([0x80 | len(data)]) if len(data) < 126 else b"\xFE" + struct.pack(">H", len(data))
        super().send(bytes([0x80 | kind]) + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def send(self, data):
        self._frame(2, data)


@dataclass(frozen=True)
class WirelessAdapter:
    """One way to reach one WiCAN, as listed on the Connection page."""
    kind: str                # "ble" | "wifi"
    device_id: str           # 12 hex digits ("" = it didn't say: locked with a password)
    host: str = ""           # Wi-Fi only

    hears_body_bus = True    # its second CAN chip hears pins 3+11 (the MongoosePro only sends there)

    @property
    def label(self):
        name = f"WiCAN Pro {self.device_id[-4:].upper()}".rstrip()
        return f"{name} ({'Bluetooth' if self.kind == 'ble' else 'Wi-Fi'})"

    name = label

    @property
    def function_library(self):
        """Where a wired adapter has its driver: j2534.shared opens this one with library()."""
        return self

    def library(self):
        from .wican_j2534 import WicanLibrary
        return WicanLibrary(self)

    def connect(self):
        """Open it and log in, if its password is known."""
        client = self.open()
        try:
            if self in PASSWORDS:
                client.login(PASSWORDS[self])
        except BaseException:
            client.close()
            raise
        return client

    def open(self):
        client = Wican(ble_http.BleLink(self.device_id) if self.kind == "ble" else WifiLink(self.host))
        client.device_id = self.device_id
        return client

    def saved(self):
        return {"kind": self.kind, "device_id": self.device_id, "host": self.host}

    @classmethod
    def from_saved(cls, d):
        try:
            if d["device_id"] and d["kind"] == "ble" or d["host"] and d["kind"] == "wifi":
                return cls(d["kind"], str(d["device_id"]), str(d.get("host", "")))
        except (KeyError, TypeError):
            pass
        return None


def _wifi_id(host):
    """The device id of the WiCAN Pro at `host` ("" = locked), None = no WiCAN."""
    try:
        status, body = WifiLink(host, timeout=3.0).request("GET", "/api/info")
        info = json.loads(body) if status == 200 else {}
        if status == 401:                      # locked with a password: its name may say who it is
            return host.split(".")[0][len("wican_"):] if host.startswith("wican_") else ""
        return info.get("device_id") if info.get("device_type") == "wican_pro" else None
    except (LinkError, ValueError, AttributeError):
        return None


def find(known=(), nearby=()):
    """The WiCANs among what ble_http.nearby() found, and those on Wi-Fi.
    `known` are device ids seen before. Returns a list of WirelessAdapter."""
    ids = sorted(filter(None, (ble_http.wican_id(name) for _address, name, _uuids in nearby)))
    out = [WirelessAdapter("ble", i) for i in ids]
    seen = set()
    for host in [f"wican_{i}.local" for i in dict.fromkeys([*ids, *known])] + [ACCESS_POINT]:
        device_id = _wifi_id(host)
        if device_id is not None and device_id not in seen:
            seen.add(device_id)
            out.append(WirelessAdapter("wifi", device_id, host))
    return out


class Wican:
    """What NoDiCE asks of a WiCAN, over either link."""

    RETRY_S = 2.0
    POLL_S = 1.0

    def __init__(self, link, sleep=time.sleep):
        self.link, self._sleep = link, sleep
        self._password = None
        self.device_id = None         # set by WirelessAdapter.open()
        self.speed = "500"            # kbit/s the engine bus has to run at (None = doesn't matter)

    def close(self):
        self.link.close()

    # ---- requests ----------------------------------------------------------

    def _call(self, method, path, doc=None, body=b"", ctype="", on_sent=None, missing_ok=False):
        if doc is not None:
            body, ctype = json.dumps(doc).encode("utf-8"), "application/json"
        status, raw = self.link.request(method, path, body, ctype, on_sent)
        if status == 401 and self._password and path != LOGIN:
            self.login(self._password)               # a restart ends the login
            status, raw = self.link.request(method, path, body, ctype, on_sent)
        if status in (200, 202):
            return raw
        if status == 404 and missing_ok:
            return None
        if status == 401:
            if self.link.where == "Bluetooth":
                raise WicanError("The WiCAN still has its factory Bluetooth passkey. Choose your own on its "
                                 "web page (Bluetooth settings), then pair it with Windows again.")
            raise PasswordNeeded("This WiCAN asks for its admin password.")
        if status == 423:
            raise WicanError("The WiCAN is flashing an ECU right now.")
        try:
            why = str(json.loads(raw)["error"])
        except (ValueError, KeyError, TypeError):
            why = f"error {status}"
        raise WicanError(f"The WiCAN refused: {why}")

    def _json(self, method, path, doc=None, missing_ok=False):
        raw = self._call(method, path, doc, missing_ok=missing_ok)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise LinkError("the WiCAN sent an answer NoDiCE can't read") from None

    def login(self, password):
        try:
            self._json("POST", LOGIN, {"password": password})
        except PasswordNeeded:
            raise PasswordNeeded("That's not this WiCAN's admin password.") from None
        self._password = password

    def status(self, since=0):
        st = self._json("GET", f"/api/scripts/status?since={since}", missing_ok=True)
        if st is None:
            raise WicanError(NEEDS_FIRMWARE)
        return st

    # ---- is it ready? --------------------------------------------------------

    def info(self):
        return self._json("GET", "/api/info")

    def has_card(self):
        return bool(self._json("GET", "/api/status").get("bits", {}).get("sdcard_mounted"))

    def j2534_port(self):
        """Its TCP port for wican_j2534.py (Wi-Fi only)."""
        if self.link.where != "Wi-Fi":
            return None
        return int(self._json("GET", "/api/settings/j2534_server").get("port") or 6809)

    def _settings(self):
        """SETTINGS, with what depends on the connection and the car."""
        out = {page: dict(keys) for page, keys in SETTINGS.items()}
        if getattr(self.link, "over_lan", False):
            out["j2534_server"]["allow_lan"] = OVER_LAN
        if self.speed is None:
            del out["can_manager"]["baud"]
        else:
            out["can_manager"]["baud"] = _speed(self.speed)
        return out

    def wrong_settings(self):
        """What has to change before NoDiCE can use it, in words ([] = ready)."""
        out = []
        for page, keys in self._settings().items():
            now = self._json("GET", f"/api/settings/{page}", missing_ok=True)
            if now is None:
                raise WicanError(NEEDS_FIRMWARE)
            wrong = [text for key, (ok, _new, text) in keys.items() if not ok(now.get(key))]
            out += wrong
            if not wrong and now.get("pending_reboot"):
                out.append("Restart, so that saved settings take effect")
        return out

    def fix_settings(self, on_status, wait_s=120.0):
        """Change them and restart the WiCAN, then wait until it's back."""
        for page, keys in self._settings().items():
            now = self._json("GET", f"/api/settings/{page}")
            new = dict(now)
            for key, (ok, value, _text) in keys.items():
                if not ok(now.get(key)):
                    new[key] = value(now.get(key)) if callable(value) else value
            if new != now:
                self._json("PUT", f"/api/settings/{page}", new)
        on_status("Restarting the WiCAN with the new settings...")
        if not self._json("POST", "/api/settings/submit").get("reboot"):
            self._json("POST", "/api/restart")
        end = time.monotonic() + wait_s
        self._sleep(5.0)
        while True:
            try:
                left = self.wrong_settings()
                break
            except LinkError:
                if time.monotonic() > end:
                    raise WicanError(f"The WiCAN didn't come back after its restart. If this PC was on the "
                                     f"WiCAN's own Wi-Fi, connect to it again.") from None
                self._sleep(self.RETRY_S)
        if left:
            raise WicanError("The WiCAN didn't take these settings: " + "; ".join(left))
        on_status("The WiCAN is set up.")

    # ---- the job -------------------------------------------------------------

    def _patiently(self, what, on_status, should_stop, tries=5):
        """Do something that may safely be done twice; again if the link drops."""
        for n in range(1, tries + 1):
            try:
                return what()
            except PairingNeeded:
                raise
            except LinkError as exc:
                if n == tries or should_stop():
                    raise
                on_status(f"Connection trouble ({exc}). Trying again...")
                self._sleep(self.RETRY_S)

    def _put(self, path, data, on_sent=None):
        raw = self._call("POST", "/api/fs/upload?path=" + path, body=data,
                         ctype="application/octet-stream", on_sent=on_sent)
        try:
            size = json.loads(raw).get("size")
        except (ValueError, AttributeError):
            size = None
        if size != len(data):
            raise LinkError(f"{path} didn't arrive whole")

    def send_job(self, image, on_status, on_progress, should_stop=lambda: False, job=None):
        """Put the script and the job for this 2 MB image on the memory card,
        or a `job` that is built already.

        on_progress(done, total) in bytes. Returns False if stopped."""
        with open(wican.SCRIPT_PATH, "rb") as fh:
            script = fh.read()
        job = job or wican.build_job(image)
        stamp = hashlib.sha256(script + job).hexdigest().encode("ascii")

        def again(what):
            return self._patiently(what, on_status, should_stop)

        again(self.stay_awake)
        again(self._put_wake_script)
        if again(lambda: self._call("GET", "/api/fs/download?path=" + STAMP, missing_ok=True)) == stamp:
            on_status("The WiCAN already has this file.")
            return True
        files = [(SCRIPT, script)] + [(f"{JOB}.{i}", p) for i, p in enumerate(wican.job_parts(job))]
        again(lambda: self._put(STAMP, b"-"))
        if not self._send(files, again, on_status, on_progress, should_stop):
            return False
        again(lambda: self._put(STAMP, stamp))
        return True

    def _put_wake_script(self):
        """The rule's script lives in the WiCAN itself, so only write it when it's not there."""
        with open(wican.WAKE_SCRIPT_PATH, "rb") as fh:
            script = fh.read()
        if self._call("GET", "/api/fs/download?path=" + WAKE_SCRIPT, missing_ok=True) != script:
            self._put(WAKE_SCRIPT, script)

    def _send(self, files, again, on_status, on_progress, should_stop):
        total, done = sum(len(d) for _p, d in files), 0
        what = f"the file ({total / 1e6:.1f} MB)" if total > 1e6 else "the script"
        on_status(f"Sending {what} to the WiCAN over {self.link.where}")
        for path, data in files:
            if should_stop():
                return False
            again(lambda: self._put(path, data, lambda n: on_progress(done + n, total)))
            done += len(data)
            on_progress(done, total)
        return True

    def read_ecu(self, regions, on_status, on_state, on_progress, should_stop=lambda: False, stock=None):
        """Read [start, end) regions of the ECU's flash. Changes nothing.

        With NoDiCE's loader, or Volvo's when `stock` brings it ([(address, data)]).

        The WiCAN reads them to its memory card, then they come over here.
        Returns {start address: bytes}, or None if stopped."""
        def again(what):
            return self._patiently(what, on_status, should_stop)

        for lo, hi in [] if stock else regions:
            if not 0 <= lo < hi <= fl.FLASH_SIZE or lo % fl.UNIT or hi % fl.UNIT:
                raise ValueError(f"Can't read 0x{lo:X}-0x{hi - 1:X}: over Wireless, NoDiCE reads the 2 MB flash "
                                 "in 0x100-byte steps.")
        with open(wican.SCRIPT_PATH, "rb") as fh:
            files = [(READ_SCRIPT, fh.read()), (READ_JOB + ".0", wican.build_read_job(stock=stock))]
        again(self.stay_awake)
        again(self._put_wake_script)
        if not self._send(files, again, on_status, on_progress, should_stop) or should_stop():
            return None
        pieces = [(at, min(at + wican.PART, hi)) for lo, hi in regions for at in range(lo, hi, wican.PART)]
        total, out = sum(hi - lo for lo, hi in pieces), {}
        checks, more = [], True

        def line(text):
            nonlocal more
            if text.startswith("#part "):
                _, n, check = text.split()
                if int(n) == len(checks):
                    checks.append(check)
            elif text == "#more":
                more = True
            else:
                on_status(text)
        while more:
            more, n = False, len(checks)
            had = sum(hi - lo for lo, hi in pieces[:n])
            self._wait_for_chip()
            run = self._start({"path": READ_SCRIPT, "params": {
                "job": READ_JOB, "mode": "read", "regions": [list(p) for p in pieces[n:]], "out": READ_OUT,
                "first": n, "max_ms": READ_MS}})
            self.follow(run, line, on_state, lambda done, _t: on_progress(had + done, total), should_stop)
            if more and len(checks) == n or not more and len(checks) != len(pieces):
                raise WicanError("Part of the WiCAN's report got lost. Read again.")
            if more:
                on_status("The WiCAN runs a script for an hour at most, so it starts again here for the rest.")
        on_status(f"Fetching what it read over {self.link.where} ({total / 1e6:.1f} MB)")
        for i, ((lo, hi), check) in enumerate(zip(pieces, checks)):
            if should_stop():
                return None
            out[lo] = again(lambda: self._fetch(f"{READ_OUT}.{i}", hi - lo, check))
            on_progress(sum(map(len, out.values())), total)
        return out

    def _fetch(self, path, size, check):
        data = self._call("GET", "/api/fs/download?path=" + path)
        ours = ("%08X" % fl.crc32(data) if len(check) == 8 else
                "%08X%08X" % wican.word_sums(data + bytes(-len(data) % 4)))
        if len(data) != size or ours != check:
            raise LinkError(f"{path} didn't arrive whole")
        return data

    def forget_job(self):
        """Send everything again next time."""
        try:
            self._put(STAMP, b"-")
        except (LinkError, WicanError):
            pass

    def volts(self):
        """The battery voltage the WiCAN measures, or None."""
        doc = self._json("GET", "/api/sleep", missing_ok=True) or {}
        v = doc.get("voltage")
        return float(v) if isinstance(v, (int, float)) and v > 5 else None

    def stay_awake(self, seconds=AWAKE_S):
        """Its power saving switches the WiCAN off after a few minutes under
        about 13 V, so in any car without a charger. Hold that off."""
        try:
            self._json("POST", "/api/sleep/keep_awake", {"seconds": seconds, "by": "NoDiCE"}, missing_ok=True)
        except PasswordNeeded:
            raise
        except WicanError:
            pass                                     # it has nothing to hold off

    def start(self, mode):
        """Start the job that was sent. Returns the run's number."""
        self._wait_for_chip()
        return self._start({"path": SCRIPT, "params": {"job": JOB, "mode": mode}})

    def start_text(self, script, params):
        """Start a script that isn't on the card (8 KB at most, all included)."""
        return self._start({"src": script, "params": params})

    def stop_run(self, wait_s=5.0):
        """Stop a run that isn't flashing and wait until it has ended."""
        self._json("POST", "/api/scripts/stop")
        end = time.monotonic() + wait_s
        while self.busy(self.status()) and time.monotonic() < end:
            self._sleep(0.1)

    def _start(self, what):
        """Start this script by itself. Returns the run's number."""
        self._patiently(self.stay_awake, lambda m: None, lambda: False)
        before = self.status()
        if self.busy(before):
            raise WicanError("The WiCAN is already busy with a job.")
        self.unlock(before)
        try:
            for n in range(5, -1, -1):
                try:
                    return self._json("POST", "/api/scripts/run", dict(what, **{"async": True}))["run"]
                except WicanError as exc:            # the wake rule's script runs for a moment now and then
                    if not n or "busy" not in str(exc):
                        raise
                    self._sleep(1.0)
        except (LinkError, KeyError):
            # The answer got lost, so it may have started. Look, never start twice.
            now = self._patiently(self.status, lambda m: None, lambda: False)
            if now.get("run") != before.get("run") or now.get("running"):
                return now.get("run")
            raise

    @staticmethod
    def busy(st):
        """Is a job running? (The wake rule's short script isn't one.)"""
        return bool(st.get("running")) and st.get("async") is not False

    def unlock(self, st):
        """After a job that was stopped or cut off while it wrote, the WiCAN lets
        nothing else on the car's buses, so nothing could wake the car."""
        if st.get("lock") in ("failed", "recovery") and not st.get("running"):
            self._json("POST", "/api/scripts/release", {"ack": True})

    def _wait_for_chip(self):
        left = chip_free_at.pop(self.device_id, 0) - time.monotonic()
        if left > 0:
            self._sleep(left)

    def wake(self):
        """Wake every module on both buses. Returns the names of the buses it
        went out on (the body bus goes through the WiCAN's second CAN chip).

        The body bus goes first: it must never be the only one asleep."""
        self.unlock(self.status())
        self._wait_for_chip()
        buses = ["HS", "MS"]
        for left in (2, 1, 0):
            try:
                self._can_send("ms", WAKE, WAKE)
                break
            except WicanError:                       # on the bench there is no body bus, or that chip is busy
                if left:
                    self._sleep(1.0)
                else:
                    buses = ["HS"]
        self._can_send("can", STOP_READING, WAKE)
        return buses

    def wake_and_set_clock(self, on_status):
        """What the wired adapter does after every job and for Wake buses."""
        buses = self.wake()
        on_status(f"Woke the buses ({' + '.join(buses)}).")
        if "MS" in buses:
            self.set_clock(on_status)

    def set_clock(self, on_status):
        """The dashboard clock to this PC's time. Says nothing if there's no
        dashboard: an ECU on the bench is fine too."""
        from .operations import CLOCK_GAP_S, CLOCK_REPEATS, CLOCK_SETTLE_S
        try:
            for i in range(CLOCK_REPEATS):
                self._sleep(CLOCK_GAP_S if i else CLOCK_SETTLE_S)
                now = time.localtime()
                self._can_send("ms", *(f.data.hex().upper() for f in messages.set_dim_time(now.tm_hour, now.tm_min)))
        except (LinkError, WicanError):
            return
        on_status(f"Set the dashboard clock to {now.tm_hour:02d}:{now.tm_min:02d}.")

    def _wake_after(self, on_status):
        """After a job that wrote to the ECU. The WiCAN also does it by itself."""
        try:
            self.wake_and_set_clock(on_status)
        except (LinkError, WicanError) as exc:
            on_status(f"Couldn't wake the buses from here ({exc}). The WiCAN does it by itself within a few "
                      "seconds. If the dash stays dark, press Wake buses.")

    def wait_for_power_up(self, on_status, should_stop=lambda: False):
        """The wired operations.wait_for_power_up(), run on the WiCAN itself:
        from here a message would take longer than the ECU listens."""
        from .operations import CAUGHT_TEXT, POWER_UP_S
        with open(wican.CATCH_SCRIPT_PATH, encoding="utf-8") as fh:
            text = fh.read()
        run = self.start_text(text, {"seconds": POWER_UP_S})
        on_status("The WiCAN is calling the ECU. Switch its power on now (off first, if it's on)...")
        end = time.monotonic() + POWER_UP_S + 60
        while True:
            if should_stop():
                self.stop_run()
                st = self.status()
                if st.get("run") != run or st.get("phase") != "caught":
                    self.wake_and_set_clock(on_status)
                    on_status("Stopped.")
                    return False
            else:
                st = self._patiently(self.status, on_status, should_stop)
            if st.get("run") != run:
                raise WicanError("The WiCAN restarted, so it lost power too. Switch only the ECU's power, then try again.")
            if not self.busy(st):
                break
            if time.monotonic() > end:
                raise WicanError("The WiCAN doesn't come to an end. Press Stop, or unplug it and try again.")
            self._sleep(self.POLL_S)
        if st.get("phase") == "caught":
            on_status(CAUGHT_TEXT)
            return True
        self.wake_and_set_clock(on_status)
        if st.get("phase") == "missed":
            on_status(f"The ECU didn't answer within {POWER_UP_S // 60} minutes. Try again.")
            return False
        raise WicanError("The WiCAN stopped: " + str((st.get("result") or {}).get("error") or "it didn't say why"))

    def _can_send(self, bus, *frames):
        r = self._json("POST", "/api/can/send", {
            "bus": bus, "frames": [{"id": "000FFFFE", "ext": True, "data": f} for f in frames]})
        if not r.get("ok"):
            raise WicanError("Nobody on the car's bus answered the WiCAN. Is it plugged in, with the ignition on?")

    def follow(self, run, on_status, on_state, on_progress, should_stop=lambda: False):
        """Show how the run is going until it ends. Raises WicanError if it
        ended badly. A lost connection doesn't matter: the WiCAN carries on."""
        since, phase, seen, lost, stopping, said = 0, None, None, False, False, ""
        while True:
            try:
                if should_stop() and not stopping:
                    self._json("POST", "/api/scripts/stop")
                    stopping = True
                st = self.status(since)
            except PairingNeeded:
                raise
            except LinkError as exc:
                if should_stop():
                    raise WicanError("Not connected, so the WiCAN can't be stopped from here: it carries on by "
                                     "itself. Keep the ECU powered. Press Flash again to see how it's "
                                     "going.") from None
                if not lost:
                    on_status(f"Lost the connection ({exc}). The WiCAN carries on by itself. Reconnecting...")
                lost = True
                self._sleep(self.RETRY_S)
                continue
            if lost:
                on_status("Connected again.")
                lost = False
            if st.get("run") != run:
                self._wake_after(on_status)
                raise WicanError("The WiCAN restarted part-way. Keep the ECU powered and press Flash again.")
            if st.get("phase") != phase:
                phase = st.get("phase")
                if phase in PHASES:
                    on_status(PHASES[phase])
                    on_state("compare")              # moves until there are numbers
            for line in st.get("log", []):
                said = str(line.get("msg", ""))
                on_status(said)
            since = max([since] + [line.get("n", 0) for line in st.get("log", [])])
            p = st.get("progress") or {}
            now = (p.get("done", 0), p.get("total", 0))
            if now != seen and now[1]:
                on_progress(*now)
            seen = now
            if not self.busy(st):
                return self._outcome(st, said, on_status)
            self._sleep(self.POLL_S)

    def _outcome(self, st, said, on_status):
        result = st.get("result") or {}
        if st.get("phase") in ("written", "failed"):     # the car is still asleep, see the script
            self._wake_after(on_status)
            if st["phase"] == "failed":
                raise WicanError(f"The WiCAN stopped: {said}")
            if result.get("ok"):
                return
        if result.get("ok") and not st.get("abort_requested"):
            self.set_clock(on_status)                    # the script woke the car itself
            return
        why = str(result.get("error") or "the script ended without saying why")
        asleep = ""
        if st.get("lock") == "idle" and st.get("phase") not in ("", "check the file"):
            # Nothing was written. If it was cut off it couldn't wake the car.
            try:
                self.wake()
            except (LinkError, WicanError):
                asleep = " The car may still be asleep: press Wake buses."
        if "killed" in why and st.get("lock") == "idle":
            raise WicanError("Stopped. Nothing was changed on the ECU." + asleep)
        if "job file" in why or "memory card" in why:
            self.forget_job()
        raise WicanError(f"The WiCAN stopped: {why}.{asleep}" if asleep else "The WiCAN stopped: " + why)
