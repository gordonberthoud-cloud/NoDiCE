"""Load a J2534 driver .dll and call its functions.

This is a faithful, thin wrapper over the J2534 v04.04 API:

    J2534Library  -> load the driver, open the physical adapter
    J2534Channel  -> one connected bus (connect, filter, read, write)

It deliberately contains no Volvo/protocol logic. Higher layers build on it.

NOTE: This can only run on Windows with a real adapter installed, because it
loads the vendor's Windows driver. On other systems importing it is fine, but
`J2534Library.load()` will fail -- by design.
"""

import ctypes
import os
import threading
import time

from . import constants as c
from .dllinfo import dll_bits, process_bits
from .errors import J2534Error, check
from .structs import PASSTHRU_MSG, make_sconfig_list


class J2534Library:
    """A loaded driver .dll plus one opened adapter."""

    def __init__(self, dll_path):
        self.dll_path = dll_path
        self._dll = None
        self.device_id = None
        # One driver call at a time per adapter. A job's thread and the battery
        # voltage reader share the open adapter, and not every vendor driver
        # copes with two calls at once.
        self.lock = threading.RLock()

    # -- loading / opening ----------------------------------------------------
    def load(self):
        """Load the driver .dll into this process.

        Checks the obvious failure causes first so the error says what's
        actually wrong (missing file, 32/64-bit mismatch) instead of a bare
        Windows code.
        """
        if not os.path.exists(self.dll_path):
            raise J2534Error(
                f"The adapter's driver file is missing: {self.dll_path} -- "
                "reinstall the adapter's J2534 driver software."
            )
        lib_bits, app_bits = dll_bits(self.dll_path), process_bits()
        if lib_bits and lib_bits != app_bits:
            raise J2534Error(
                f"The adapter's driver is {lib_bits}-bit but this NoDiCE is "
                f"{app_bits}-bit, so Windows can't load it ({self.dll_path}). "
                f"A {lib_bits}-bit NoDiCE build is needed for this adapter."
            )
        try:
            # J2534 drivers use the Windows stdcall convention -> WinDLL.
            self._dll = ctypes.WinDLL(self.dll_path)
        except AttributeError as exc:  # ctypes.WinDLL missing (non-Windows)
            raise J2534Error(
                "J2534 drivers only load on Windows (ctypes.WinDLL unavailable)"
            ) from exc
        except OSError as exc:
            raise J2534Error(
                f"Windows couldn't load the adapter driver {self.dll_path}: {exc}"
            ) from exc
        try:
            self._bind()
        except AttributeError as exc:  # a required PassThru* function is missing
            raise J2534Error(
                f"The adapter driver {self.dll_path} is missing a J2534 function: {exc}"
            ) from exc
        return self

    def _bind(self):
        d = self._dll
        # Signatures per the J2534 v04.04 header. Arg types kept simple
        # (c_void_p / c_ulong / pointers) to match the C ABI.
        d.PassThruOpen.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        d.PassThruClose.argtypes = [ctypes.c_ulong]
        d.PassThruConnect.argtypes = [
            ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        d.PassThruDisconnect.argtypes = [ctypes.c_ulong]
        d.PassThruReadMsgs.argtypes = [
            ctypes.c_ulong, ctypes.POINTER(PASSTHRU_MSG),
            ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong,
        ]
        d.PassThruWriteMsgs.argtypes = [
            ctypes.c_ulong, ctypes.POINTER(PASSTHRU_MSG),
            ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong,
        ]
        d.PassThruStartMsgFilter.argtypes = [
            ctypes.c_ulong, ctypes.c_ulong,
            ctypes.POINTER(PASSTHRU_MSG), ctypes.POINTER(PASSTHRU_MSG),
            ctypes.POINTER(PASSTHRU_MSG), ctypes.POINTER(ctypes.c_ulong),
        ]
        d.PassThruStopMsgFilter.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
        if hasattr(d, "PassThruStartPeriodicMsg"):      # only the 250k Volvos need it
            d.PassThruStartPeriodicMsg.argtypes = [
                ctypes.c_ulong, ctypes.POINTER(PASSTHRU_MSG),
                ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong,
            ]
        d.PassThruIoctl.argtypes = [
            ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p,
        ]
        d.PassThruReadVersion.argtypes = [
            ctypes.c_ulong, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
        ]
        d.PassThruGetLastError.argtypes = [ctypes.c_char_p]

    def open(self):
        """Open the physical adapter; returns our device id."""
        dev = ctypes.c_ulong(0)
        rc = self._dll.PassThruOpen(None, ctypes.byref(dev))
        check(rc, self, "PassThruOpen")
        self.device_id = dev.value
        return self.device_id

    def close(self):
        if self._dll is not None and self.device_id is not None:
            with self.lock:
                self._dll.PassThruClose(self.device_id)
            self.device_id = None

    def read_vbatt(self):
        """Battery voltage at OBD pin 16, in volts (the READ_VBATT ioctl)."""
        mv = ctypes.c_ulong(0)
        with self.lock:
            rc = self._dll.PassThruIoctl(self.device_id, c.READ_VBATT, None, ctypes.byref(mv))
        check(rc, self, "PassThruIoctl(READ_VBATT)")
        return mv.value / 1000.0

    # -- info -----------------------------------------------------------------
    def read_version(self):
        """Return (firmware, dll, api) version strings reported by the driver."""
        fw = ctypes.create_string_buffer(256)
        dll = ctypes.create_string_buffer(256)
        api = ctypes.create_string_buffer(256)
        rc = self._dll.PassThruReadVersion(self.device_id, fw, dll, api)
        check(rc, self, "PassThruReadVersion")
        return (
            fw.value.decode(errors="replace"),
            dll.value.decode(errors="replace"),
            api.value.decode(errors="replace"),
        )

    def last_error(self):
        buf = ctypes.create_string_buffer(256)
        try:
            self._dll.PassThruGetLastError(buf)
        except Exception:
            return None
        return buf.value.decode(errors="replace")

    # -- channels -------------------------------------------------------------
    def connect(self, protocol_id, flags, baudrate):
        """Connect one bus and return a J2534Channel."""
        ch = ctypes.c_ulong(0)
        with self.lock:
            rc = self._dll.PassThruConnect(
                self.device_id, protocol_id, flags, baudrate, ctypes.byref(ch)
            )
        check(rc, self, "PassThruConnect")
        return J2534Channel(self, ch.value, protocol_id, flags, baudrate)

    # context manager sugar
    def __enter__(self):
        if self._dll is None:
            self.load()
        if self.device_id is None:
            self.open()
        return self

    def __exit__(self, *exc):
        self.close()


class J2534Channel:
    """One connected bus. Create via J2534Library.connect()."""

    READ_SLICE_MS = 50

    def __init__(self, library, channel_id, protocol_id, flags, baudrate):
        self._lib = library
        self._dll = library._dll
        self._lock = library.lock
        self.channel_id = channel_id
        self.protocol_id = protocol_id
        self.tx_flags = flags & c.CAN_29BIT_ID  # carry 29-bit flag onto sends
        self.baudrate = baudrate

    def set_config(self, params):
        """Apply a list of (parameter_id, value) tuples via SET_CONFIG ioctl."""
        cfg, _backing = make_sconfig_list(params)
        with self._lock:
            rc = self._dll.PassThruIoctl(
                self.channel_id, c.SET_CONFIG, ctypes.byref(cfg), None
            )
        check(rc, self._lib, "PassThruIoctl(SET_CONFIG)")

    def get_config(self, parameter):
        """Read one config value back (GET_CONFIG ioctl). Raises on driver error."""
        cfg, arr = make_sconfig_list([(parameter, 0)])
        with self._lock:
            rc = self._dll.PassThruIoctl(
                self.channel_id, c.GET_CONFIG, ctypes.byref(cfg), None
            )
        check(rc, self._lib, "PassThruIoctl(GET_CONFIG)")
        return int(arr[0].Value)

    def start_pass_filter(self, mask, pattern):
        """Install a PASS filter. `mask`/`pattern` are 4-byte CAN-id templates.

        A pass filter of mask=0,pattern=0 lets every message through, which is
        what the passive sniffer wants.
        """
        mask_msg = self._template_msg(mask)
        pattern_msg = self._template_msg(pattern)
        msg_id = ctypes.c_ulong(0)
        with self._lock:
            rc = self._dll.PassThruStartMsgFilter(
                self.channel_id, c.PASS_FILTER,
                ctypes.byref(mask_msg), ctypes.byref(pattern_msg), None,
                ctypes.byref(msg_id),
            )
        check(rc, self._lib, "PassThruStartMsgFilter(PASS_FILTER)")
        return msg_id.value

    def start_periodic(self, data, interval_ms, tx_flags=0):
        """Let the adapter repeat a message by itself until the channel closes.
        `data` is the whole message (a K-line one has no CAN id)."""
        msg = self._template_msg(data)
        msg.TxFlags = tx_flags
        msg_id = ctypes.c_ulong(0)
        with self._lock:
            rc = self._dll.PassThruStartPeriodicMsg(
                self.channel_id, ctypes.byref(msg), ctypes.byref(msg_id), interval_ms)
        check(rc, self._lib, "PassThruStartPeriodicMsg")
        return msg_id.value

    def clear_rx_buffer(self):
        with self._lock:
            self._dll.PassThruIoctl(self.channel_id, c.CLEAR_RX_BUFFER, None, None)

    def clear_tx_buffer(self):
        with self._lock:
            self._dll.PassThruIoctl(self.channel_id, c.CLEAR_TX_BUFFER, None, None)

    def write_many(self, frames, timeout=200):
        """Send several raw CAN frames in ONE PassThruWriteMsgs call.

        `frames` = [(can_id, payload, extended), ...]. Like the old tool's
        batch send: one USB transfer instead of one per frame. With a timeout
        the call returns once all were sent; 0 queues them and returns.
        """
        if not frames:
            return
        arr = (PASSTHRU_MSG * len(frames))()
        for msg, (can_id, payload, extended) in zip(arr, frames):
            msg.ProtocolID = self.protocol_id
            msg.TxFlags = self.tx_flags | (c.CAN_29BIT_ID if extended else 0)
            data = bytes([(can_id >> 24) & 0xFF, (can_id >> 16) & 0xFF,
                          (can_id >> 8) & 0xFF, can_id & 0xFF]) + bytes(payload)
            msg.DataSize = len(data)
            for i, b in enumerate(data):
                msg.Data[i] = b
        num = ctypes.c_ulong(len(frames))
        with self._lock:
            rc = self._dll.PassThruWriteMsgs(self.channel_id, arr, ctypes.byref(num), timeout)
        check(rc, self._lib, "PassThruWriteMsgs")

    def write(self, can_id, payload, extended=True, timeout=200):
        """Send one raw CAN frame."""
        msg = PASSTHRU_MSG()
        msg.ProtocolID = self.protocol_id
        msg.TxFlags = self.tx_flags | (c.CAN_29BIT_ID if extended else 0)
        data = bytes(
            [
                (can_id >> 24) & 0xFF,
                (can_id >> 16) & 0xFF,
                (can_id >> 8) & 0xFF,
                can_id & 0xFF,
            ]
        ) + bytes(payload)
        msg.DataSize = len(data)
        for i, b in enumerate(data):
            msg.Data[i] = b
        num = ctypes.c_ulong(1)
        with self._lock:
            rc = self._dll.PassThruWriteMsgs(
                self.channel_id, ctypes.byref(msg), ctypes.byref(num), timeout
            )
        check(rc, self._lib, "PassThruWriteMsgs")

    def _received(self, max_msgs, timeout):
        """[(message, size)]: what arrived, at most `max_msgs`, waiting up to `timeout` ms.

        When the wait ends before all `max_msgs` are there, the adapter says
        "timeout" or "buffer empty" AND hands over the ones it has. Those count:
        dropping them left only full batches, so the quiet body bus looked dead
        (Gordon's 60 s listen, 2026-12-29).
        """
        arr = (PASSTHRU_MSG * max_msgs)()
        # Long waits are done in short slices so the adapter is free between
        # them (the battery voltage reader needs it during a long erase).
        deadline = time.monotonic() + timeout / 1000.0
        while True:
            left = max(0, int((deadline - time.monotonic()) * 1000))
            num = ctypes.c_ulong(max_msgs)
            with self._lock:
                rc = self._dll.PassThruReadMsgs(
                    self.channel_id, arr, ctypes.byref(num), min(left, self.READ_SLICE_MS)
                )
            ended = rc in (c.ERR_BUFFER_EMPTY, c.ERR_TIMEOUT)
            if not ended:
                check(rc, self._lib, "PassThruReadMsgs")
            # Some drivers leave the count alone when nothing came; those messages have no size.
            got = [(m, m.DataSize) for m in arr[:min(num.value, max_msgs)] if m.DataSize >= 4]
            if got or not ended or left <= self.READ_SLICE_MS:
                return got

    def read(self, max_msgs=16, timeout=100):
        """Read up to `max_msgs` frames. Returns a list of (can_id, payload).

        An empty list is normal: it just means nothing arrived before the
        timeout. Only a genuine driver error raises.
        """
        out = []
        for msg, size in self._received(max_msgs, timeout):
            can_id = (
                (msg.Data[0] << 24)
                | (msg.Data[1] << 16)
                | (msg.Data[2] << 8)
                | msg.Data[3]
            )
            payload = bytes(msg.Data[4:size])
            out.append((can_id, payload))
        return out

    def read_timed(self, max_msgs=64, timeout=100):
        """Like read(), but also returns each frame's adapter timestamp.

        Returns a list of (can_id, payload, timestamp_us). The timestamp is the
        adapter's own microsecond clock for when the frame arrived, stamped
        before USB -- that is what the timing probe measures. Our own
        transmitted echoes (RxStatus bit 0) are skipped; while only listening
        there are none.
        """
        out = []
        for msg, size in self._received(max_msgs, timeout):
            if msg.RxStatus & 0x01:          # our own TX echo, not a bus frame
                continue
            can_id = (
                (msg.Data[0] << 24)
                | (msg.Data[1] << 16)
                | (msg.Data[2] << 8)
                | msg.Data[3]
            )
            payload = bytes(msg.Data[4:size])
            out.append((can_id, payload, int(msg.Timestamp)))
        return out

    def _template_msg(self, four_bytes):
        msg = PASSTHRU_MSG()
        msg.ProtocolID = self.protocol_id
        msg.TxFlags = self.tx_flags
        b = bytes(four_bytes)
        msg.DataSize = len(b)
        for i, v in enumerate(b):
            msg.Data[i] = v
        return msg

    def disconnect(self):
        if self._dll is not None and self.channel_id is not None:
            with self._lock:
                self._dll.PassThruDisconnect(self.channel_id)
            self.channel_id = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.disconnect()
