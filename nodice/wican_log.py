"""The Logger over a WiCAN Pro.

The WiCAN asks the ECU for the values itself, 20 times a second, and stamps the
time (data/wican/p1_me9_log.be). This side fetches the samples in batches, so
Bluetooth's delay doesn't slow logging down. The WiCAN keeps the last 96 lines:
a hiccup of a few seconds loses nothing.

Never tried on a real WiCAN Pro.
"""

import base64
import collections
import contextlib
import struct
import time

from . import wican
from .operations import LoggerSession
from .wican_link import LinkError, WicanError

MINUTES = 30          # then the script ends and is started again; so it also ends if this PC is gone


def script_text():
    """The script without its comments and indentation (8 KB is the limit)."""
    with open(wican.LOG_SCRIPT_PATH, encoding="utf-8") as fh:
        lines = [line.split(" # ")[0].strip() for line in fh]
    return "\n".join(line for line in lines if line and not line.startswith("#"))


class _Conn:
    """What LoggerSession.run() wants of a connection."""

    def __init__(self, client):
        self.can, self.client = self, client

    def clear_rx(self):
        pass

    clear_tx = clear_rx


class WicanLoggerSession(LoggerSession):
    LINK_POLL_S = 0.15        # how often to fetch samples
    READY_S = 30.0            # for the ECU to take the list
    SAMPLE_S = 3.0            # without one for this long: a failed read

    def __init__(self, adapter, parameters, password=None, on_status=None):
        super().__init__(None, parameters)
        self._adapter, self._password = adapter, password
        self._on_status = on_status or (lambda m: None)
        self._run = None                       # the script's run, None = not running
        self._since = 0
        self._news = collections.deque()       # (ms, value bytes), or (None, why a read failed)
        self._part = None                      # a sample whose other lines are still to come
        self._last_ms = self._offset_ms = None
        self._ms = 0
        self.missed = 0                        # lines that were gone before we fetched them

    @contextlib.contextmanager
    def _open(self):
        client = self._adapter.open()
        try:
            if self._password:
                client.login(self._password)
            yield _Conn(client)
        finally:
            try:
                if self._run is not None:
                    client.stop_run()
            except (LinkError, WicanError):
                pass                           # it ends by itself after MINUTES
            finally:
                client.close()

    # ---- the script ----------------------------------------------------------

    def _size(self):
        return sum(p.size for p in self.parameters)

    def _register(self, conn):
        """Start the script with the current list and wait for the ECU's yes."""
        client = conn.client
        if client.status().get("running"):
            if self._run is None:
                raise WicanError("The WiCAN is already busy with a job.")
            client.stop_run()
        self._run, self._part = None, None
        self._news.clear()
        labels = b"".join(struct.pack(">I", p.addr)[1:] + bytes([p.size]) for p in self.parameters)
        self._since = 0
        run = client.start_text(script_text(), {"list": labels.hex(), "size": self._size(), "minutes": MINUTES})
        self._run, self._ready = run, False
        end = time.monotonic() + self.READY_S
        while not self._ready:
            self._fetch(client)
            if self._ready:
                break
            if self._run is None or time.monotonic() > end:
                raise WicanError(self._news[-1][1] if self._news else "The WiCAN didn't start logging.")
            time.sleep(self.LINK_POLL_S)

    def _fetch(self, client):
        """Take over the lines that are new since the last time."""
        st = client.status(self._since)
        if st.get("run") != self._run:
            self._run = None
            self._news.append((None, "the WiCAN restarted"))
            return
        for line in st.get("log", []):
            n, text = line.get("n", 0), str(line.get("msg", ""))
            if self._since and n > self._since + 1:
                if not self.missed:
                    self._on_status("The wireless connection is too slow for this many parameters: "
                                    "some samples are missing.")
                self.missed += n - self._since - 1
                self._part = None
            self._since = n
            self._line(text)
        if not st.get("running"):
            self._run = None
            result = st.get("result") or {}
            if not result.get("ok"):
                self._news.append((None, str(result.get("error") or "the script stopped").strip()))

    def _line(self, text):
        if text == "ready":
            self._ready = True
        elif text[:1] == "!":
            self._news.append((None, text[1:]))
        elif text[:1] in ("=", "+"):
            if text[0] == "=":
                self._part, self._ready = b"", True
            if self._part is None:
                return
            self._part += base64.b64decode(text[1:])
            if len(self._part) >= 4 + self._size():
                self._news.append((struct.unpack(">I", self._part[:4])[0], self._part[4:]))
                self._part = None

    # ---- what LoggerSession.run() calls ---------------------------------------

    def _poll(self, conn):
        end = time.monotonic() + self.SAMPLE_S
        while not self._news:
            if self._run is None:                       # its time was up, or it failed
                self._register(conn)
            self._fetch(conn.client)
            if not self._news:
                if time.monotonic() > end:
                    raise RuntimeError("no values from the WiCAN")
                time.sleep(self.LINK_POLL_S)
        ms, data = self._news.popleft()
        if ms is None:
            raise RuntimeError(data)
        self._ms = ms
        return self._split(data)

    def _when(self, _elapsed):
        """The WiCAN's clock, which also started before we did."""
        if self._last_ms is None:
            self._offset_ms = self._ms
        elif self._ms < self._last_ms:                  # it restarted
            self._offset_ms += self._ms - self._last_ms - 50
        self._last_ms = self._ms
        return (self._ms - self._offset_ms) / 1000.0
