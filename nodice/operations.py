"""High-level operations the UI (and scripts) call.

Single place where the actual adapter work lives, so the window and any
fallback scripts behave identically. Nothing here knows about tkinter; callers
pass small callbacks for output, progress and status.

Operations map 1:1 to the buttons in the window:
    detect_adapters / identify_adapter   -> Connection
    read_identity / wakeup / test         -> Flasher (Test/Wakeup) + Connection
    LoggerSession                         -> Logger
    dump_memory                           -> Flasher (Read)
    flash_firmware                        -> Flasher (Flash)  [auto-backup + write]

Read-type operations cannot harm the ECU. flash_firmware WRITES; it takes a
full backup of the target regions first and expects the UI to have confirmed.
Ported faithfully from the old P1/D2 code and UNVERIFIED on a real car.
"""

import copy
import csv
import os
import threading
import time

from .can.frame import CanFrame
from .can.traffic import RecordingChannel, TrafficRecorder, noting
from . import checksums, checksums_me7, j2534, obd
from .platforms import p1, generic, kline_bridge, me7, registry, tcu_aw55, tcu_tf80
from .protocols import d2, isotp
from .protocols import uds as uds_proto
from .protocols import kwp as kwp_proto
from .protocols import tp20
from .protocols import security as _sec
from .logging_params import load_parameters
from .formats import load_firmware


# ---------------------------------------------------------------------------
# Adapter discovery / identify
# ---------------------------------------------------------------------------

def detect_adapters():
    return j2534.list_installed_devices()


def identify_adapter(device):
    lib = j2534.shared.acquire(device.function_library)
    try:
        info = {"opened": True, "firmware": None, "driver": None, "api": None}
        try:
            fw, dll, api = lib.read_version()
            info.update(firmware=fw, driver=dll, api=api)
        except j2534.J2534Error:
            pass
        return info
    finally:
        j2534.shared.release(lib)


def check_kline(device):
    """Can the adapter open a K-line, as a 250k Volvo needs? Opens and closes it; nothing is sent.
    Returns (ok, text)."""
    lib = j2534.shared.acquire(device.function_library)
    try:
        return kline_bridge.check(lib)
    finally:
        j2534.shared.release(lib)


# ---------------------------------------------------------------------------
# A connected D2 session (opens adapter + one CAN channel)
# ---------------------------------------------------------------------------

# HS CAN speed for every connection (the Connection page's CAN Baud Rate);
# None = the platform default (500k on P1).
HS_BAUDRATE = None


class D2Connection:
    """Opens the adapter and a D2 channel; use as a context manager."""

    def __init__(self, device, pins=p1.PINS_DEFAULT, pass_all=False, with_ms=False, recorder=None,
                 ms_pass_all=False, baudrate=None, listen_only=False, kline=True):
        self.device = device
        self.kline = kline             # False: no K-line message, whatever the speed
        self.listen_only = listen_only  # a 250k car may be listened to without its K-line message, nothing more
        self.baudrate = baudrate       # HS speed for just this connection; None = HS_BAUDRATE
        self.ms_pass_all = ms_pass_all
        self.recorder = recorder
        self.pins = pins
        self.pass_all = pass_all
        self.with_ms = with_ms
        self._lib = None
        self._channel = None
        self._ms_channel = None
        self._bridge = None
        self.bridge_error = None       # why a 250k car's K-line message isn't running, if it isn't
        self.can = None        # HS bus (engine ECU)
        self.ms = None         # MS bus, when asked for and the adapter allows it
        self.ms_error = None

    @property
    def buses(self):
        """Every open bus: [HS] or [HS, MS]."""
        return [b for b in (self.can, self.ms) if b is not None]

    def __enter__(self):
        baudrate = self.baudrate or HS_BAUDRATE
        self._lib = j2534.shared.acquire(self.device.function_library)
        if baudrate == kline_bridge.BAUDRATE and self.kline:
            try:
                self._bridge = kline_bridge.open_bridge(self._lib)
            except Exception as exc:   # not every adapter has a K-line
                self.bridge_error = str(exc)
                if not self.listen_only:
                    j2534.shared.release(self._lib)
                    self._lib = None
                    raise RuntimeError(kline_bridge.missing(exc)) from exc
        try:
            self._channel, self.can = p1.open_d2_channel(
                self._lib, pass_all=self.pass_all, pins=self.pins, baudrate=baudrate
            )
        except BaseException:
            if self._bridge is not None:
                self._bridge.disconnect()
            j2534.shared.release(self._lib)
            self._lib = None
            raise
        if self.with_ms:
            if not p1.ms_bus_possible(self.pins):
                self.ms_error = "HS is already using pins 3+11"
            else:
                try:
                    self._ms_channel, self.ms = p1.open_ms_channel(self._lib, pass_all=self.ms_pass_all)
                except Exception as exc:  # best effort, like the old tool
                    self.ms_error = str(exc)
        if self.recorder is not None:
            self.can = RecordingChannel(self.can, self.recorder, "HS")
            if self.ms is not None:
                self.ms = RecordingChannel(self.ms, self.recorder, "MS")
        return self

    def __exit__(self, *exc):
        try:
            for ch in (self._ms_channel, self._channel, self._bridge):
                if ch is not None:
                    try:
                        ch.disconnect()
                    except Exception:
                        pass
        finally:
            if self._lib is not None:
                j2534.shared.release(self._lib)
                self._lib = None


# ---------------------------------------------------------------------------
# Non-D2 platforms: UDS / KWP / TP2.0 over ISO-TP (all NEVER TESTED)
# ---------------------------------------------------------------------------

class ClientConnection:
    """Opens the adapter and an ISO-TP link for a UDS/KWP/TP2.0 platform, and
    hands back a protocol client. Context manager, like D2Connection.

    The identifiers and baud come from the platform; none of this has run on a
    car, so the caller shows the NEVER-TESTED warning first. `client` is a
    uds.UdsClient, kwp.KwpClient, or (for TP2.0) a kwp.KwpClient on a TP2.0
    link; `kind` is the protocol family string.
    """

    def __init__(self, device, platform, pins=None, ecu=0x10, recorder=None):
        self.device = device
        self.platform = platform
        self.pins = pins
        self.ecu = ecu
        self.recorder = recorder
        self.kind = registry.protocol(platform)
        self._lib = None
        self._channel = None
        self.channel = None
        self.link = None
        self.client = None

    def __enter__(self):
        baud = registry.default_baud(self.platform)
        self._lib = j2534.shared.acquire(self.device.function_library)
        try:
            if self.kind == "tp20":
                # VAG: 11-bit CAN, dynamic channel to the module.
                self._channel, self.channel = generic.open_can_channel(
                    self._lib, baud=baud, extended=False, pins=self.pins)
                chan = RecordingChannel(self.channel, self.recorder, "HS") if self.recorder else self.channel
                self.link = tp20.Tp20Link(chan, dest=0x01).open()
                self.client = kwp_proto.KwpClient(self.link)
            else:
                tx, rx, ext = generic.iso_tp_ids(self.kind, ecu=self.ecu)
                self._channel, self.channel = generic.open_can_channel(
                    self._lib, baud=baud, extended=ext, pins=self.pins)
                chan = RecordingChannel(self.channel, self.recorder, "HS") if self.recorder else self.channel
                self.link = isotp.IsoTpLink(chan, tx_id=tx, rx_id=rx, extended=ext)
                self.client = (uds_proto.UdsClient(self.link) if self.kind == "uds"
                               else kwp_proto.KwpClient(self.link))
        except BaseException:
            j2534.shared.release(self._lib)
            self._lib = None
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self._channel is not None:
                try:
                    self._channel.disconnect()
                except Exception:
                    pass
        finally:
            if self._lib is not None:
                j2534.shared.release(self._lib)
                self._lib = None


def _client_identity(conn, on_status):
    """Identity for a UDS/KWP platform: VIN and whatever id the stack offers."""
    result = {"platform": conn.platform, "protocol": conn.kind, "untested": True}
    client = conn.client
    try:
        if conn.kind == "uds":
            if hasattr(client, "session"):
                try:
                    client.session(0x03)
                except Exception:
                    pass
            on_status("Asking for the VIN (UDS read-by-identifier)...")
            vin = client.read_vin() if hasattr(client, "read_vin") else None
            if vin:
                result["vin"] = vin
        else:  # kwp and tp20 (VAG/EDC17) both ride the KWP service layer
            if hasattr(client, "start_session"):
                try:
                    client.start_session()
                except Exception:
                    pass
            on_status("Reading ECU identification (KWP2000)...")
            result["ecu_raw"] = client.read_identification()
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
    return result


def _client_read_dtcs(conn, on_status):
    on_status("Reading trouble codes...")
    client = conn.client
    if conn.kind == "uds":
        return client.read_dtcs()
    return client.read_dtcs()   # KWP/TP20 both expose read_dtcs


def _uds_read_refused(exc, address):
    """Turn a UDS negative response during a memory read into a plain message
    that says what to do -- in particular, that a locked ECU needs its PIN."""
    where = f"at 0x{address:X}"
    if exc.needs_unlock:
        return (f"The ECU refused to read memory {where} because it needs a security "
                f"unlock (its PIN) first. {exc.advice} NoDiCE does not send the PIN on "
                f"the read yet, so reading this ECU needs the PIN step wired in (and the "
                f"PIN itself). ({exc})")
    tail = f" {exc.advice}" if exc.advice else ""
    return f"The ECU refused to read memory {where}.{tail} ({exc})"


def _uds_security_unlock(client, platform, security, on_status):
    """Unlock security access on a UDS client using the car's PIN, so that a
    0x23 read (firmware read or RAM logging) the ECU gates behind security
    access is allowed. No-op (with a note) when no PIN is supplied -- the read
    then goes ahead, and an honest "needs the PIN" message fires if the ECU
    refuses. Raises UdsError if the PIN is wrong, with the plain advice."""
    pin = (security or {}).get("pin")
    if not pin:
        on_status("(No PIN entered -- if this ECU locks its memory, the read will "
                  "report that it needs the PIN.)")
        return
    key_fn = _sec.build_key_fn(registry.protocol(platform), pin=pin)
    if key_fn is None or not hasattr(client, "unlock"):
        return
    on_status("Unlocking the ECU with the PIN (security access)...")
    client.unlock(key_fn)
    on_status("Security access granted.")


def _client_read_regions(device, platform, ecu_addr, regions, out_path, image_size,
                         pins, on_status, on_progress, should_stop, security=None):
    """Read regions from a UDS/KWP ECU via the upload service. NEVER TESTED.

    On a Volvo UDS ECU the firmware read (0x23) is normally gated behind security
    access, so a PIN in `security` unlocks first."""
    kind = registry.protocol(platform)
    rec = _new_recorder("Read", max_frames=READ_LOG_FRAMES)
    on_status = noting(rec, on_status)
    image = bytearray(b"\xFF" * image_size) if image_size else bytearray()
    total_done = 0
    try:
        with ClientConnection(device, platform, pins=pins, ecu=ecu_addr, recorder=rec) as conn:
            client = conn.client
            if hasattr(client, "session"):
                try:
                    client.session(0x03)        # UDS: extended diagnostic session
                except Exception as exc:  # noqa: BLE001
                    on_status(f"(session request not accepted: {exc})")
            elif hasattr(client, "start_session"):
                try:
                    client.start_session()      # KWP/TP20: diagnostic session
                except Exception as exc:  # noqa: BLE001
                    on_status(f"(session request not accepted: {exc})")
            if kind == "uds":
                _uds_security_unlock(client, platform, security, on_status)
            for lo, hi in regions:
                if should_stop():
                    break
                size = hi - lo
                base = total_done
                if kind == "uds":
                    # Match the old tool: read with 0x23 ReadMemoryByAddress in
                    # 0x100-byte blocks (its UDSReader used 0x23, not the 0x35
                    # upload service). The old tool framed it as ALFID 0x44 with a
                    # single size byte, which truncates a 0x100 block to 0 -- a
                    # bug; NoDiCE uses the correct 4-byte-addr / 2-byte-size form
                    # so a full 0x100 block reads properly. First thing to confirm
                    # on a car.
                    on_status(f"Reading 0x{size:X} bytes from 0x{lo:X} (UDS 0x23 read-by-address)...")
                    data = bytearray()
                    off = 0
                    while off < size and not should_stop():
                        block = min(0x100, size - off)
                        try:
                            data += client.read_memory_by_address(lo + off, block,
                                                                  addr_bytes=4, size_bytes=2)
                        except uds_proto.UdsError as exc:
                            raise RuntimeError(_uds_read_refused(exc, lo + off)) from exc
                        off += block
                        on_progress(base + off)
                    data = bytes(data)
                else:
                    on_status(f"Reading 0x{size:X} bytes from 0x{lo:X} ({kind.upper()} upload)...")
                    data = client.upload(lo, size, on_progress=lambda n: on_progress(base + n))
                if image_size:
                    image[lo:lo + len(data)] = data
                else:
                    image += data
                total_done += len(data)
            with open(out_path, "wb") as fh:
                fh.write(bytes(image))
            on_status(f"Saved {len(image)} bytes to {out_path}.")
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()
    return len(image)


def _client_flash(device, platform, ecu_addr, firmware_path, base_address,
                  pins, on_status, on_progress, should_stop, key_fn=None, sbl_path=None):
    """Write firmware to a UDS/KWP ECU via the standard download sequence.
    NEVER TESTED. Most ECUs require a security unlock; `key_fn(seed)->key` does
    it (built from the car's PIN on Volvo UDS, or the ECU's SA2 bytecode on
    VAG). Without it the ECU refuses at that step, reported plainly.

    On the UDS platforms, if `sbl_path` names a secondary-bootloader (loader)
    .vbf, it is downloaded to RAM and started (routine 0x0301 at the VBF's
    `call` address) before the flash, and a valid-application check (routine
    0x0304) is run after -- the old tool's loadBootloader / startBootloader /
    checkValidApplication."""
    kind = registry.protocol(platform)
    fw = load_firmware(firmware_path, base_address=base_address)
    rec = _new_recorder("Flash")
    on_status = noting(rec, on_status)
    written = 0
    try:
        with ClientConnection(device, platform, pins=pins, ecu=ecu_addr, recorder=rec) as conn:
            client = conn.client
            if hasattr(client, "session"):
                on_status("Entering the programming session...")
                client.session(0x02)            # programming session
            if hasattr(client, "unlock"):
                on_status("Security access (seed/key)...")
                if key_fn is None:
                    client.request_seed()       # will raise if the ECU demands a key
                    on_status("(No PIN/SA2 given for this ECU; continuing -- "
                              "a locked ECU will refuse the write.)")
                else:
                    client.unlock(key_fn)
                    on_status("Security access granted.")
            # UDS: download the loader (secondary bootloader) to RAM and start it,
            # like the old tool's loadBootloader + startBootloader, before flash.
            if kind == "uds" and sbl_path:
                sbl = load_firmware(sbl_path)
                for addr, data in sbl.chunks:
                    on_status(f"Loading the loader: 0x{len(data):X} bytes to 0x{addr:X}...")
                    client.download(addr, bytes(data))
                on_status(f"Starting the loader at 0x{sbl.call:X} (routine 0x0301)...")
                client.start_bootloader(sbl.call)
            for addr, data in fw.chunks:
                if should_stop():
                    break
                # The old tool erased each region (Routine Control 0xFF00) right
                # before transferring it, on the UDS platforms. Match that order;
                # without the erase a real UDS ECU refuses the download. KWP/TP2.0
                # ECUs carry their own erase inside the download flow, so only the
                # UDS kind erases here.
                if kind == "uds" and hasattr(client, "erase"):
                    on_status(f"Erasing 0x{len(data):X} bytes at 0x{addr:X} (UDS routine 0xFF00)...")
                    client.erase(addr, len(data))
                on_status(f"Writing 0x{len(data):X} bytes to 0x{addr:X} ({kind.upper()} download)...")
                written += client.download(addr, bytes(data), on_progress=on_progress)
            if kind == "uds" and sbl_path and hasattr(client, "check_valid_application"):
                on_status("Checking the application is valid (routine 0x0304)...")
                client.check_valid_application()
            if kind == "uds":
                tail = ("" if sbl_path else
                        " (no loader was given, so the loader/valid-app steps were skipped)")
                on_status(f"Written (NEVER TESTED -- verify on a spare ECU before a real car).{tail}")
            else:  # tp20 / kwp (VAG): the key is only one piece
                on_status("Written (NEVER TESTED -- verify on a spare ECU; a VAG flash image also "
                          "needs Bosch compression and the internal checksums, not yet built).")
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()
    return {"written": True, "bytes": written}


# ---------------------------------------------------------------------------
# PIN recovery (Volvo UDS security access)
# ---------------------------------------------------------------------------
# The old VolvoTools' working PIN step was UDS-only: ask a module for a seed,
# compute the key from a guessed 5-byte PIN with the Volvo algorithm, send it,
# and repeat until the module accepts one. Reimplemented from that method (not
# copied), using nodice.protocols.security.volvo_uds_key. D2 cars have no
# seed/key login, so this never applied to them -- which is why the PIN page is
# gated to the Volvo UDS platforms. NEVER TESTED on a car.

# Seed/key NRCs that mean "wrong key, try the next PIN".
_PIN_WRONG_NRCS = {0x33, 0x35}        # securityAccessDenied, invalidKey
# NRCs that mean the module has locked out and wants a cooldown / reset.
_PIN_LOCKOUT_NRCS = {0x36, 0x37}      # exceededNumberOfAttempts, requiredTimeDelayNotExpired


def brute_force_volvo_pin(client, start=0, end=0xFFFFFF, level=0x01,
                          on_status=None, on_progress=None, should_stop=None,
                          on_lockout=None, progress_every=256):
    """Try each candidate 5-byte PIN in [start, end] against a Volvo UDS module
    until one is accepted. `client` only needs request_seed(level) ->3 seed
    bytes and send_key(level+1, key); it raises uds.UdsError (with .nrc) on a
    refusal. Pure driver -- no hardware -- so it can be unit-tested.

    Returns a dict: found (int PIN or None), tried (int), stopped (bool),
    locked (bool), already_open (bool, module gave an all-zero seed)."""
    on_status = on_status or (lambda m: None)
    on_progress = on_progress or (lambda n: None)
    should_stop = should_stop or (lambda: False)

    def result(**kw):
        base = {"found": None, "tried": tried, "stopped": False,
                "locked": False, "already_open": False}
        base.update(kw)
        return base

    tried = 0
    pin = start
    while pin <= end:
        if should_stop():
            return result(stopped=True)
        seed = bytes(client.request_seed(level))
        if len(seed) == 3 and not any(seed):
            return result(already_open=True)      # module isn't asking for a key
        key = _sec.volvo_uds_key(_sec.pin_to_bytes(pin), seed)
        try:
            client.send_key(level + 1, key)
        except uds_proto.UdsError as exc:
            if exc.nrc in _PIN_LOCKOUT_NRCS:
                on_status(f"Module locked out after {tried:,} tries; recovering...")
                if on_lockout is not None and on_lockout():
                    continue                       # recovered: retry the SAME pin
                return result(locked=True)
            if exc.nrc not in _PIN_WRONG_NRCS:
                raise                              # an unexpected refusal
            # wrong key -> next candidate
        else:
            on_status(f"PIN found: 0x{pin:010X}")
            tried += 1
            return result(found=pin, tried=tried)
        tried += 1
        pin += 1
        if tried % progress_every == 0:
            on_progress(tried)
            on_status(f"Tried {tried:,} of {end - start + 1:,}  (next 0x{pin:010X})")
    on_progress(tried)
    return result()


def crack_volvo_uds_pin(device, platform, ecu_addr, pins=None, start=0,
                        end=0xFFFFFF, on_status=None, on_progress=None,
                        should_stop=None):
    """Open a Volvo UDS module and brute-force its security PIN. Only valid on
    the Volvo UDS platforms (registry.pin_crackable). NEVER TESTED on a car."""
    on_status = on_status or (lambda m: None)
    if not registry.pin_crackable(platform):
        raise ValueError(f"{platform} has no brute-forceable Volvo UDS PIN")
    rec = _new_recorder("PIN crack")
    on_status = noting(rec, on_status)
    try:
        with ClientConnection(device, platform, pins=pins, ecu=ecu_addr, recorder=rec) as conn:
            client = conn.client
            on_status(f"Opening module 0x{ecu_addr:02X} ({registry.label(platform)})...")
            try:
                client.session(0x03)               # extended session: where security lives
            except Exception as exc:
                on_status(f"(extended session not accepted: {exc}; trying anyway)")

            def recover():
                """Clear a lockout: reset the ECU, re-enter the session, pause.
                Best-effort; True if it looks recovered."""
                try:
                    client.ecu_reset(0x01)
                except Exception:
                    pass
                time.sleep(2.0)
                try:
                    client.session(0x03)
                except Exception:
                    return False
                return True

            on_status(f"Trying PINs 0x{start:010X}-0x{end:010X}...")
            return brute_force_volvo_pin(
                client, start=start, end=end, on_status=on_status,
                on_progress=on_progress, should_stop=should_stop, on_lockout=recover)
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()


# ---------------------------------------------------------------------------
# Simple actions
# ---------------------------------------------------------------------------

def wakeup(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Wake buses button: wake every bus, then set the dashboard clock."""
    on_status = on_status or (lambda m: None)
    with D2Connection(device, pins, with_ms=True) as conn:
        on_status("Sending CAN wakeup" + (" (HS + MS buses)..." if conn.ms else " (HS bus)..."))
        d2.bootloader.wake_up(conn.buses)
        on_status("Wakeup sent.")
        set_dim_clock(conn, on_status)


POWER_UP_S = 300
CAUGHT_TEXT = ("Caught it: the ECU is waiting in its bootloader. Leave its power on, don't press Wake buses, "
               "and flash a good file now.")


def wait_for_power_up(device, ecu_addr, pins=p1.PINS_DEFAULT, on_status=None, should_stop=None, seconds=POWER_UP_S):
    """Wait for power-up button: catch an engine ECU whose software crashes.
    Writes nothing. True = it's in its bootloader (and the buses stay asleep:
    the wake-up message would restart it), False = not caught."""
    on_status = on_status or (lambda m: None)
    rec = _new_recorder("PowerUp", max_frames=READ_LOG_FRAMES)
    try:
        with D2Connection(device, pins, with_ms=True, recorder=rec) as conn:
            on_status("Calling the ECU. Switch its power on now (off first, if it's on)...")
            others = [b for b in conn.buses if b is not conn.can]
            caught = None
            try:
                caught = d2.bootloader.catch_at_power_up(conn.can, others, ecu_addr, seconds, on_status, should_stop)
            finally:
                if not caught:
                    _wake_buses(conn, on_status)
            on_status(CAUGHT_TEXT if caught else "Stopped." if caught is None else
                      f"The ECU didn't answer within {seconds // 60} minutes. Try again.")
            return bool(caught)
    finally:
        if rec is not None:
            rec.close()


def set_clock(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Set Clock button: set the dashboard clock to this PC's time.

    The old tool only ever set the clock at the very end of a flash, right
    after waking the buses (WakeUpFinish -> SetDIMTime). We do the same: wake
    every bus first, then send the time to the DIM on the 125k MS bus.

    The first on-car run (v0.5.3) sent the right bytes but the clock didn't
    move, and the CAN log only had our own frames: nothing ever listened. So
    this now also LISTENS on the MS bus (every frame, no filter) and records
    it all to the CAN traffic log, and tells you plainly:
      * whether the MS bus is alive at all (other modules' chatter heard),
      * whether the DIM answers a harmless identification read (B9 F0),
      * what the DIM says to the time message (accepted / refused / silent).
    That answers "is our MS channel deaf/one-way, or is the DIM ignoring it?".
    Returns that diagnosis as a dict (also handy for tests).
    """
    on_status = on_status or (lambda m: None)
    rec = _new_recorder("set-clock")
    try:
        return _set_clock(device, pins, on_status, rec)
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()       # safe twice; the first run's log was never closed


def _set_clock(device, pins, on_status, rec):
    status = noting(rec, on_status)
    with D2Connection(device, pins, with_ms=True, recorder=rec, ms_pass_all=True) as conn:
        if conn.ms is None:
            raise RuntimeError("Couldn't set the dashboard clock: " + _no_ms_reason(conn))
        diag = {}

        status("Listening to the MS (body) bus for a moment...")
        before = _ms_listen(conn.ms, MS_LISTEN_S)
        diag["chatter_before_wake"] = len(before)

        try:
            d2.bootloader.wake_up(conn.buses)
            status("Woke the buses (HS + MS).")
        except Exception as exc:  # noqa: BLE001 - keep going; the time send is what matters
            status(f"(Couldn't send the wakeup first: {exc}; carrying on...)")
        after = _ms_listen(conn.ms, CLOCK_SETTLE_S)
        diag["chatter_after_wake"] = len(after)
        diag["ids_heard"] = len({f.can_id for f in before + after})

        status("Asking the dashboard (DIM) to identify itself (read-only)...")
        conn.ms.send_many(d2.messages.encode_request(d2.messages.ECU.DIM, [0xB9, 0xF0]))
        diag["dim_ident"] = _dim_reply(_ms_listen(conn.ms, DIM_REPLY_S), 0xB9)

        status("Sending the time to the dashboard...")
        replies = []
        now = time.localtime()
        for i in range(CLOCK_REPEATS):
            now = time.localtime()
            conn.ms.send_many(d2.messages.set_dim_time(now.tm_hour, now.tm_min))
            replies.append(_dim_reply(_ms_listen(conn.ms, max(CLOCK_GAP_S, DIM_REPLY_S)), 0xB0))
        diag["time_replies"] = replies
        diag["time"] = f"{now.tm_hour:02d}:{now.tm_min:02d}"

        for line in _clock_report(diag):
            status(line)
        return diag


def listen_body_bus(device, on_status=None):
    """Listen to body bus button: 60 s listen-only on the 125k MS bus (see
    bus_finder.listen_body_bus). Logged to the CAN traffic logs."""
    from . import bus_finder
    on_status = on_status or (lambda m: None)
    rec = _new_recorder("listen-body-bus")
    try:
        return bus_finder.listen_body_bus(device, on_status=on_status, recorder=rec)
    finally:
        if rec is not None:
            rec.close()


def find_body_bus(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Find body bus button: try each way to open the 125k MS bus and report
    which one hears the car (see bus_finder). Logged to the CAN traffic logs."""
    from . import bus_finder
    on_status = on_status or (lambda m: None)
    rec = _new_recorder("find-body-bus")
    try:
        return bus_finder.find_body_bus(device, pins, on_status, recorder=rec)
    finally:
        if rec is not None:
            rec.close()


def sleep_test(device, pins=p1.PINS_DEFAULT, which="ms", on_status=None):
    """Sleep test button: sleep ONE bus for a few seconds, then wake both."""
    from . import bus_finder
    on_status = on_status or (lambda m: None)
    rec = _new_recorder("sleep-test-" + which)
    try:
        bus_finder.sleep_test(device, pins, which, noting(rec, on_status), recorder=rec)
    finally:
        if rec is not None:
            rec.close()


# Set clock diagnosis: how long to listen, and how a D2 reply is recognised.
MS_LISTEN_S = 1.0
DIM_REPLY_S = 0.5
DIM_TX_ID = 0x000FFFFE     # the D2 request id we send on; never a module's reply


def _ms_listen(ch, seconds):
    """Read (and, through the recorder, log) every MS frame for `seconds`."""
    out = []
    deadline = time.monotonic() + seconds
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        out.extend(ch.receive(max_frames=64, timeout_ms=max(1, int(min(left, 0.1) * 1000))))
    return out


def _dim_reply(frames, service):
    """Classify what the DIM (0x51) said to `service` among `frames`.

    A D2 reply's first frame has bit 0x80 set in byte 0, the module address in
    byte 1, and service + 0x40 (or 0x7F then the service, for a refusal) after
    it. Returns ("ok", hex) / ("refused", hex) / ("silent", "").
    """
    for f in frames:
        d = bytes(f.data)
        if len(d) < 3 or not d[0] & 0x80 or d[1] != d2.messages.ECU.DIM or f.can_id == DIM_TX_ID:
            continue
        text = f"{f.can_id:08X}: " + " ".join(f"{b:02X}" for b in d)
        if d[2] == (service + 0x40) & 0xFF:
            return ("ok", text)
        if d[2] == 0x7F and len(d) >= 4 and d[3] == service:
            return ("refused", text)
    return ("silent", "")


def _clock_report(diag):
    """Plain-English summary of a Set clock run, one line each."""
    lines = []
    heard = diag["chatter_before_wake"] + diag["chatter_after_wake"]
    if heard:
        lines.append(f"MS bus is alive: heard {heard} frames from {diag['ids_heard']} different CAN ids.")
    else:
        lines.append("MS bus: heard NOTHING from any other module (not even normal chatter). "
                     "With the key on that usually means our MS channel isn't receiving "
                     "(adapter pins 3+11 / 125k), so the DIM probably never got the time either.")
    kind, text = diag["dim_ident"]
    lines.append({"ok": f"DIM answered the identification read: {text}",
                  "refused": f"DIM refused the identification read: {text}",
                  "silent": "DIM did not answer the identification read."}[kind])
    answers = [r for r in diag["time_replies"] if r[0] != "silent"]
    if not answers:
        lines.append(f"Sent {diag['time']} to the dashboard; the DIM gave NO reply to it.")
    elif any(r[0] == "ok" for r in answers):
        lines.append(f"Sent {diag['time']}; the DIM ACCEPTED it: "
                     + next(r[1] for r in answers if r[0] == "ok"))
    else:
        lines.append(f"Sent {diag['time']}; the DIM REFUSED it: " + answers[0][1])
    lines.append("Check the dashboard clock. The full CAN log is in Settings > CAN traffic logs.")
    return lines


# Dashboard (DIM) display settings. EXPERIMENTAL -- the command bytes come from
# a VIDA capture (see cem-dim-dem-research), not the old tool's source, and have
# not been confirmed on a car. Each is a write to the cluster on the 125k MS
# bus; the UI labels them experimental. Buses are woken first, like Set clock.
_DIM_ACTIONS = {
    "temp_c":   (lambda: d2.messages.dim_set_temp_unit(True),  "outside temperature to °C"),
    "temp_f":   (lambda: d2.messages.dim_set_temp_unit(False), "outside temperature to °F"),
    "clock_24": (lambda: d2.messages.dim_set_clock_24h(True),  "clock to 24-hour"),
    "clock_12": (lambda: d2.messages.dim_set_clock_24h(False), "clock to 12-hour"),
    "sweep":    (lambda: d2.messages.dim_gauge_sweep(),        "a gauge sweep"),
    "lamps":    (lambda: d2.messages.dim_lamp_test(),          "a warning-lamp test"),
}


def dim_action(device, pins, action, on_status=None):
    """Send one experimental DIM display command (see _DIM_ACTIONS)."""
    on_status = on_status or (lambda m: None)
    frames_fn, what = _DIM_ACTIONS[action]
    rec = _new_recorder("dim-" + action)
    try:
        _dim_action(device, pins, frames_fn, what, on_status, rec)
    finally:
        if rec is not None:
            rec.close()


def _dim_action(device, pins, frames_fn, what, on_status, rec):
    with D2Connection(device, pins, with_ms=True, recorder=rec) as conn:
        if conn.ms is None:
            raise RuntimeError("Couldn't reach the dashboard: " + _no_ms_reason(conn))
        try:
            d2.bootloader.wake_up(conn.buses)
        except Exception:  # noqa: BLE001 - the write is what matters
            pass
        time.sleep(CLOCK_SETTLE_S)
        on_status(f"Setting {what}...")
        conn.ms.send_many(frames_fn())
        time.sleep(0.2)
    on_status(f"Sent: {what}. (Experimental -- check the dashboard; tell me if it didn't take.)")


LISTEN_S = 1.0             # a running engine network sends hundreds of messages a second
LISTEN_BRIDGE_S = 4.0      # a 250k car may only connect its network after the K-line message (every 2 s)
LISTEN_ENOUGH = 5          # this many messages, and the speed is right


def find_can_speed(device, pins=p1.PINS_DEFAULT, on_status=None, first=500000, kline=True):
    """The engine network's speed (500000 or 250000), or None when it's silent.

    Asks nothing, because a question at the wrong speed disturbs the car. It
    isn't perfectly quiet: J2534 04.04 has no listen-only mode, so an adapter at
    the wrong speed marks what it can't read as an error until its CAN chip
    backs off. So `first`, the selected platform's speed, is tried first.
    `kline` = may the K-line message for 250k cars run while it listens at 250k?
    """
    on_status = on_status or (lambda m: None)
    speeds = [first] + [b for b in (500000, 250000) if b != first]
    for baud in speeds:
        on_status(f"Listening to the car's network at {baud // 1000}k (no questions yet)...")
        heard = 0
        with D2Connection(device, pins, pass_all=True, baudrate=baud, listen_only=True, kline=kline) as conn:
            if conn.bridge_error:
                on_status(f"(The K-line message couldn't be started on this adapter: {conn.bridge_error}. A 250k car "
                          "may stay silent without it.)")
            wait = LISTEN_BRIDGE_S if baud == kline_bridge.BAUDRATE and kline else LISTEN_S
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline and heard < LISTEN_ENOUGH:
                heard += len(conn.can.receive(max_frames=32, timeout_ms=100))
        if heard >= LISTEN_ENOUGH:
            on_status(f"The car's network runs at {baud // 1000}k.")
            return baud
    return None


NOTHING_HEARD = ("Nothing was heard on the car's engine network, at 500k or at 250k, so NoDiCE asked it nothing. Turn the "
                 "ignition ON (position II, engine off) and try again. If it stays silent, check the plug in the OBD "
                 "port and try other CAN pins (Advanced).")


OLDER_CAR = ("An older P2 (up to about mid 2004) or a P80 can stay silent like this too. If it is one, pick P2 (250k) or P80 "
             "as the platform and press Identify car again.")


def identify_car(device, pins=p1.PINS_DEFAULT, on_status=None, platform=None):
    """The Identify car button. Volvo D2 platforms: find the network speed by
    listening, only then ask who's there, and say which platform fits. The
    questions are read_identity's, the same ones as always.

    With P1 selected the K-line stays unused, unless the network is heard at
    250k (so it's no P1), and a silent car is asked at the P1's speed anyway,
    as NoDiCE always did."""
    on_status = on_status or (lambda m: None)
    if platform is not None and registry.protocol(platform) != "d2":
        return read_identity(device, pins, on_status, platform=platform)
    first = HS_BAUDRATE or registry.default_baud(platform)
    is_p1 = platform in (None, "P1")
    baud = find_can_speed(device, pins, on_status, first, kline=not is_p1)
    if baud is None and is_p1:
        on_status("Heard nothing. Asking anyway, as on any P1...")
        res = read_identity(device, pins, on_status, platform=platform, baudrate=first)
        if "vin_error" in res and "ecu_error" in res:
            res["hint"] = OLDER_CAR
        return res
    if baud is None:
        return {"silent": NOTHING_HEARD}
    res = read_identity(device, pins, on_status, platform=platform, baudrate=baud)
    res["baudrate"] = baud
    res["platform"] = platform_at(res.get("platform"), baud, platform)
    return res


def platform_at(family, baudrate, selected=None):
    """The platform key for a car of this family (from its VIN) on a network at this speed."""
    if family is None and selected in ("P2", "P2_250"):          # no VIN, but the speed still tells which P2
        family = "P2"
    if family is None and selected == "P80" and baudrate == 250000:
        return selected
    if family == "P2" and baudrate == 250000:
        return "P2_250"
    return family


def read_identity(device, pins=p1.PINS_DEFAULT, on_status=None, platform=None, baudrate=None):
    """Identify: ask the CEM (0x50) for the VIN and vehicle configuration, and
    the engine ECU (0x7A) for its identification (B9 F0, part numbers).

    Read-only. Both requests are from the old tool's D2Messages.cpp
    (requestVIN = B9 FB, requestVehicleConfiguration = B9 FC); it defined them
    but never used them. The VIN is decoded to text and mapped to a platform
    with the old getPlatfromFromVIN() rule; raw bytes are kept for debugging.

    On a UDS/KWP platform the identity comes from that stack instead (NEVER
    TESTED on a car).
    """
    from .vehicle import decode_ecu_ident, decode_vin, describe_vin, platform_from_vin

    on_status = on_status or (lambda m: None)
    if platform is not None and registry.protocol(platform) == "ford":
        from .platforms import ford_s197
        return ford_s197.read_identity(device, pins, on_status)
    if platform is not None and registry.protocol(platform) == "subaru":
        from .platforms import subaru
        return subaru.read_identity(device, pins, on_status)
    if platform is not None and registry.protocol(platform) != "d2":
        with ClientConnection(device, platform, pins=pins) as conn:
            return _client_identity(conn, on_status)
    result = {}
    with D2Connection(device, pins, baudrate=baudrate) as conn:
        on_status("Asking the CEM for the VIN...")
        try:
            raw = d2.request.process(conn.can, d2.messages.ECU.CEM, [0xB9, 0xFB])
            result["vin_raw"] = raw
            result["vin"] = decode_vin(raw)
            result["platform"] = platform_from_vin(result["vin"])
        except Exception as exc:
            result["vin_error"] = str(exc)
        on_status("Asking the CEM for the vehicle configuration...")
        try:
            from .vehicle import decode_vehicle_config
            cfg_raw = d2.request.process(conn.can, d2.messages.ECU.CEM, [0xB9, 0xFC])
            result["config_raw"] = cfg_raw
            result["config"] = decode_vehicle_config(cfg_raw)
        except Exception as exc:
            result["config_error"] = str(exc)
        # Engine ECU identification (part numbers). Read-only, like the VIN.
        on_status("Asking the engine ECU who it is...")
        try:
            raw = d2.request.process(conn.can, d2.messages.ECU.ECM_ME, [0xB9, 0xF0], timeout_ms=1500)
            result["ecu_raw"] = raw
            result["ecu_parts"], result["ecu_text"] = decode_ecu_ident(raw)
        except Exception as exc:
            result["ecu_error"] = str(exc)
    if result.get("vin"):
        result["car"] = describe_vin(result["vin"])
        # The CEM answered in D2, so a P1 here is the D2 (non-UDS) kind.
        if result["car"].get("platform"):
            result["platform"] = result["car"]["platform"]
    on_status("Identify finished.")
    return result


def read_volvo_dtcs(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Volvo's own D2 code list from the engine ECU: request AE 11 ("read 2-byte
    DTCs"), the counterpart of the old tool's clearDTCMsgs (AF 11). Read-only.
    The reply layout isn't confirmed on a P1 yet, so the raw bytes are kept."""
    on_status = on_status or (lambda m: None)
    with D2Connection(device, pins) as conn:
        on_status("Asking the engine ECU for its Volvo code list (D2)...")
        raw = d2.request.process(conn.can, d2.messages.ECU.ECM_ME, [0xAE, 0x11], timeout_ms=1500, trim=True)
    return {"raw": raw, "codes": parse_volvo_dtcs(raw)}


def read_car_config(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Read and decode the CEM's car configuration (read-only).

    Asks the CEM (0x50) for vehicle identity (B9 FB) and the car-configuration
    block (B9 FC), the same read-only requests the Identify button uses, then
    decodes every byte into plain English via nodice.car_config. Changing any
    of it needs the car's CEM PIN (service A3) plus the write command, neither
    of which NoDiCE has, so this only reads. Raw bytes are kept for debugging.
    """
    from . import car_config
    on_status = on_status or (lambda m: None)
    result = {}
    with D2Connection(device, pins) as conn:
        on_status("Asking the CEM for vehicle identity...")
        try:
            raw = d2.request.process(conn.can, d2.messages.ECU.CEM, [0xB9, 0xFB])
            result["identity_raw"] = raw
            result["identity"] = car_config.decode_identity(raw)
        except Exception as exc:  # noqa: BLE001 - shown; the config read still runs
            result["identity_error"] = str(exc)
        on_status("Asking the CEM for the car configuration...")
        try:
            raw = d2.request.process(conn.can, d2.messages.ECU.CEM, [0xB9, 0xFC])
            result["config_raw"] = raw
            result["config"] = car_config.decode_car_config(raw)
        except Exception as exc:  # noqa: BLE001
            result["config_error"] = str(exc)
    on_status("Car configuration read.")
    return result


def parse_volvo_dtcs(raw, prefix="ECM"):
    """AE 11 reply (after module + EE 11): 2-byte codes, shown the way VIDA does,
    <module>-XXXX. Confirmed on Gordon's P1 ME9 (74 0C 22 00 29 00 -> ECM-740C,
    ECM-2200, ECM-2900) and in other D2 notes. 0000 / FFFF = empty slot.

    `prefix` labels which module the codes came from (ECM, DEM, CEM, ...)."""
    return [f"{prefix}-{raw[i]:02X}{raw[i + 1]:02X}" for i in range(0, len(raw) - 1, 2)
            if (raw[i], raw[i + 1]) not in ((0, 0), (0xFF, 0xFF))]


# D2 code prefix shown per module address, the way VIDA labels them.
_DTC_PREFIX = {0x7A: "ECM", 0x6E: "TCM", 0x1A: "DEM", 0x50: "CEM", 0x58: "SRS", 0x29: "CCM", 0x51: "DIM"}


def read_module_dtcs(device, pins, module, on_status=None):
    """Read one module's Volvo D2 codes (AE 11). `module` is (addr, label, bus).

    Engine (ECM) is on the HS bus; body modules (DEM/Haldex, CEM, SRS, ...) are
    on the 125k MS bus, so the request is sent on whichever bus the module is
    on. A module that isn't fitted just doesn't answer. Read-only."""
    on_status = on_status or (lambda m: None)
    addr, label, bus = module
    prefix = _DTC_PREFIX.get(addr, f"{addr:02X}")
    with D2Connection(device, pins, with_ms=(bus == "ms")) as conn:
        chan = conn.ms if bus == "ms" else conn.can
        if chan is None:
            raise RuntimeError(f"Couldn't open the body (MS) bus for {label}: " + _no_ms_reason(conn))
        on_status(f"Asking {label} for its codes (D2)...")
        try:
            raw = d2.request.process(chan, addr, [0xAE, 0x11], timeout_ms=1500, trim=True)
        except RuntimeError as exc:
            if "timeout" not in str(exc):
                raise
            raise RuntimeError(_no_answer(label, bus, device)) from None
    return {"addr": addr, "label": label, "raw": raw, "codes": parse_volvo_dtcs(raw, prefix)}


def clear_module_dtcs(device, pins, module, on_status=None):
    """Clear one module's D2 codes (AF 11), on the module's own bus."""
    on_status = on_status or (lambda m: None)
    addr, label, bus = module
    with D2Connection(device, pins, with_ms=(bus == "ms")) as conn:
        chan = conn.ms if bus == "ms" else conn.can
        if chan is None:
            raise RuntimeError(f"Couldn't open the body (MS) bus for {label}: " + _no_ms_reason(conn))
        on_status(f"Clearing {label}'s codes (D2)...")
        try:
            d2.request.process(chan, addr, [0xAF, 0x11], timeout_ms=3000)
        except RuntimeError as exc:
            if "timeout" not in str(exc):
                raise
            raise RuntimeError(_no_answer(label, bus, device)) from None


def read_module_software(device, pins, module, on_status=None):
    """Read one D2 module's software / part numbers (B9 F0). Read-only.

    `module` is (addr, label, bus). Returns {addr, label, raw, parts, text}.
    Uses the body-module decode, which also handles part numbers written with an
    ASCII revision letter (e.g. the Haldex DEM) and otherwise falls back to the
    engine rule."""
    from .vehicle import decode_module_ident
    on_status = on_status or (lambda m: None)
    addr, label, bus = module
    with D2Connection(device, pins, with_ms=(bus == "ms")) as conn:
        chan = conn.ms if bus == "ms" else conn.can
        if chan is None:
            raise RuntimeError(f"Couldn't open the body (MS) bus for {label}: " + _no_ms_reason(conn))
        on_status(f"Asking {label} for its software (D2 B9 F0)...")
        try:
            raw = d2.request.process(chan, addr, [0xB9, 0xF0], timeout_ms=1500, trim=True)
        except RuntimeError as exc:
            if "timeout" not in str(exc):
                raise
            raise RuntimeError(_no_answer(label, bus, device)) from None
    parts, text = decode_module_ident(raw)
    return {"addr": addr, "label": label, "raw": raw, "parts": parts, "text": text}


def read_haldex_live(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Read the Haldex (DEM, 0x1A) live data over D2 (read-only).

    Sends the known read-data-by-local-identifier requests (A6 00 <id> 01) and
    parses each reply. The DEM is on the HS bus on P1. A request the module
    refuses or doesn't answer is skipped and noted, not fatal.

    A read whose meaning/layout is confirmed on a P1 is parsed into values; one
    that isn't (e.g. the wheel-speed record) is NOT guessed -- its raw bytes are
    returned so the real layout can be worked out. Returns
    {readings: [(label, value, unit)] (confirmed only),
     unconfirmed: [(local_id, raw_bytes)], errors: [str]}. NEVER TESTED on a car."""
    from .platforms import haldex_live
    on_status = on_status or (lambda m: None)
    readings, unconfirmed, errors = [], [], []
    with D2Connection(device, pins) as conn:
        for lr in haldex_live.LIVE_READS:
            on_status(f"Reading Haldex {lr.key.replace('_', ' ')} (A6 00 {lr.local_id:02X})...")
            request_id, params = haldex_live.live_request(lr.local_id)
            try:
                payload = d2.request.process(conn.can, haldex_live.DEM, request_id, params,
                                             timeout_ms=1000, trim=True)
            except Exception as exc:  # noqa: BLE001 - report and carry on with the next read
                errors.append(f"{lr.key}: {exc}")
                continue
            if lr.confirmed:
                readings.extend(lr.parse(payload))
            else:
                unconfirmed.append((lr.local_id, bytes(payload)))
    return {"readings": readings, "unconfirmed": unconfirmed, "errors": errors}


def sweep_haldex_ids(device, pins=p1.PINS_DEFAULT, ids=None, on_status=None):
    """Discover which A6 read-data-by-local-identifier records the DEM answers.

    Read-only: for each local id it sends A6 00 <id> 01 and records whether the
    DEM replied and the raw payload -- nothing is ever written to the DEM. The
    P1 record layout differs from the P2 image we analysed, so this makes NO
    assumption about meaning; it just finds the live ids so their scaling can be
    worked out against a known driving state. Returns
    {found: [(id, raw_bytes, known_label_or_None)], empty: [ids], tried: n,
    errors: [str]}. NEVER TESTED on a car."""
    from .platforms import haldex_live
    on_status = on_status or (lambda m: None)
    if ids is None:
        ids = haldex_live.SWEEP_IDS
    found, empty, errors = [], [], []
    with D2Connection(device, pins) as conn:
        for local_id in ids:
            on_status(f"Probing Haldex record A6 00 {local_id:02X}...")
            request_id, params = haldex_live.live_request(local_id)
            try:
                payload = d2.request.process(conn.can, haldex_live.DEM, request_id, params,
                                             timeout_ms=600, trim=True)
            except Exception as exc:  # noqa: BLE001 - a no-answer id is expected, not fatal
                msg = str(exc)
                if "timeout" in msg.lower():
                    empty.append(local_id)
                else:
                    errors.append(f"A6 00 {local_id:02X}: {msg}")
                continue
            found.append((local_id, bytes(payload), haldex_live.KNOWN_IDS.get(local_id)))
    return {"found": found, "empty": empty, "tried": len(ids), "errors": errors}


# D2 module address of the Haldex (Differential Electronic Module).
HALDEX_DEM = 0x1A

# A deliberately small first read: the point of the first run is to learn whether
# the Haldex answers the checksum at all, not to dump the chip.
HALDEX_READ_TEST_START = 0x0
HALDEX_READ_TEST_LENGTH = 0x40

# Wired adapters only until this read has worked on a real P1 Haldex (Gordon,
# 2026-12-24). THEN SET THIS TO False: any adapter that passes its own test for
# "read", wireless too. Already tested over a pretend WiCAN and ELM327-type adapter.
HALDEX_READ_WIRED_ONLY = True


def _haldex_read_sanity(start, data):
    """A plain-language note on whether the returned bytes look like real memory.

    We have no P1 Haldex image to compare against, so this is only a smell test:
    a C166 reset vector begins with a JMPS (opcode 0xFA), and a block where every
    byte is identical is far more likely a status/placeholder than real flash.
    """
    if not data:
        return "No bytes came back."
    if len(set(data)) == 1:
        return (f"Every byte came back the same (0x{data[0]:02X}). That is almost certainly a "
                "status or placeholder value, not real memory -- treat this read as unconfirmed.")
    if start == 0x0:
        if data[0] == 0xFA:
            return ("The first byte is 0xFA, the C166 'JMPS' opcode a reset vector starts with -- so "
                    "this looks like plausible boot-block data. Still unconfirmed on P1.")
        return (f"The first byte is 0x{data[0]:02X}; a C166 reset vector normally starts with 0xFA "
                "(JMPS). It may still be real, but can't be confirmed -- treat with suspicion.")
    return "Bytes vary, so not an obvious placeholder, but it can't be confirmed without a known image."


def read_haldex_flash(device, pins=p1.PINS_DEFAULT, start=HALDEX_READ_TEST_START,
                      length=HALDEX_READ_TEST_LENGTH, on_status=None, should_abort=None):
    """READ-ONLY byte read of the Haldex (DEM 0x1A) memory via the D2 bootloader's
    memory-checksum command.

    Entry is the same as every other D2 bootloader job (and the old tool): put the
    bus(es) to SLEEP (0xFF 0x86), then ask the module to enter its bootloader
    (0xC0 -> expect 0xC6). It then sets the current address (0x9C) and asks for the
    checksum of a one-byte range (0xB4 -> 0xB1 <sum>); the sum of a single byte IS
    that byte, so memory is reconstructed one byte at a time. It NEVER erases or
    writes -- the only frames it can send are sleep (0xFF 0x86), enter-bootloader
    (0xC0), set-address (0x9C), checksum (0xB4) and, at the very end, the wake
    (0xFF 0xC8) + dashboard-clock that every job finishes with. Never 0xF8 (erase)
    or 0xA8 (write). It stops at the first unexpected answer, keeping the bytes it
    already has, and wakes every bus (and sets the clock) on success and on failure.

    These commands are the Volvo D2 bootloader family, confirmed against the P2
    (S60R) Haldex boot block: set-address is 0x9C (= 0x98 | count 4) and the memory
    checksum is 0xB4 (= 0xB0 | count 4), the same bytes used to read the ME9 engine
    ECU. NEVER TESTED on a Haldex, and no P1 Haldex boot block has ever been dumped,
    so whether the P1 DEM uses the same bytes and lets the checksum reach flash is
    UNPROVEN -- a clean "it didn't answer" bail is a likely, safe outcome. The P2
    boot block also range-gates the checksum to certain windows, so the Haldex may
    refuse flash addresses outright.

    Returns {data, start, length, read, bailed, reason, sanity, log}.
    """
    on_status = on_status or (lambda m: None)
    should_abort = should_abort or (lambda: False)
    data = bytearray()
    bailed = False
    reason = None
    # Record every CAN frame -- this is a never-tested read, so the frame log is
    # exactly what we learn from. Closed in the finally, success or failure.
    rec = _new_recorder("Haldex-read", max_frames=READ_LOG_FRAMES)
    log_path = rec.path if rec is not None else None
    on_status = noting(rec, on_status)
    try:
        # Open the body (MS) bus too, so sleep/wake cover BOTH buses (never sleep
        # one bus alone -> SRS light; waking both and setting the clock clears it).
        with D2Connection(device, pins, with_ms=True, recorder=rec) as conn:
            chan = conn.can
            if conn.ms_error:
                on_status(f"(MS bus not opened: {conn.ms_error}; using HS only)")
            try:
                on_status("Putting the network to sleep to enter the bootloader...")
                _sleep_buses(conn, on_status)
                on_status("Asking the Haldex to enter its bootloader (0xC0)...")
                try:
                    d2.bootloader.start_pbl(chan, HALDEX_DEM, on_status)
                except RuntimeError as exc:
                    bailed = True
                    reason = ("The Haldex didn't enter its bootloader, so nothing was read and it was "
                              "left exactly as it was. " + str(exc))
                else:
                    for i in range(length):
                        if should_abort():
                            bailed = True
                            reason = "Stopped at your request. The Haldex was only read, never written."
                            break
                        addr = start + i
                        if i % 16 == 0:
                            on_status(f"Reading Haldex memory 0x{addr:X} ({i + 1}/{length})...")
                        try:
                            d2.bootloader.set_address(chan, HALDEX_DEM, addr)
                            cs = d2.bootloader._checksum_byte(chan, HALDEX_DEM, addr)
                        except RuntimeError as exc:
                            bailed = True
                            reason = (f"The Haldex stopped answering at 0x{addr:X} ({exc}). Stopped at the "
                                      "first unexpected answer to stay safe -- nothing was written. Cycle "
                                      "the ignition to be sure the module is back to normal.")
                            break
                        if cs is None:
                            bailed = True
                            reason = (f"The Haldex gave no checksum at 0x{addr:X}. Its bootloader may not "
                                      "answer this read (the P1 Haldex may use different commands, or gate "
                                      "the checksum away from flash). Stopped -- nothing was written. Cycle "
                                      "the ignition to return it to normal.")
                            break
                        data.append(cs)
            finally:
                # Always, success or failure: wake every bus and set the clock.
                _wake_buses(conn, on_status)
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()
    return {"data": bytes(data), "start": start, "length": length, "read": len(data),
            "bailed": bailed, "reason": reason, "log": log_path,
            "sanity": _haldex_read_sanity(start, bytes(data))}


def _no_answer(label, bus, device=None):
    if bus == "ms" and getattr(device, "hears_body_bus", False):
        return (f"No response from {label} on the body (MS, 125k) bus. It may not be fitted on this car, "
                "or it's asleep: ignition ON (position II) and try again.")
    if bus == "ms":
        # Proven on the car (2026-12-08 Sleep test): NoDiCE's body-bus messages
        # DO reach the car, but nothing it receives there gets through yet. So a
        # silent body-bus module may well have done what was asked.
        return (f"NoDiCE sent the request to {label} on the body (MS, 125k) bus but can't hear "
                "replies on that bus yet, so it can't tell whether it worked. Check with your "
                "scan tool, or with the ignition OFF and back ON to position II.")
    return (f"No response from {label} on the engine (HS, {(HS_BAUDRATE or 500000) // 1000}k) bus. It may not be fitted on this car, "
            "or it's asleep: ignition ON (position II) and try again.")


def clear_volvo_dtcs(device, pins=p1.PINS_DEFAULT, on_status=None):
    """D2 AF 11: clear the engine ECU's stored codes (old tool's clearDTCMsgs)."""
    on_status = on_status or (lambda m: None)
    with D2Connection(device, pins) as conn:
        on_status("Clearing the engine ECU's Volvo code list (D2)...")
        d2.request.process(conn.can, d2.messages.ECU.ECM_ME, [0xAF, 0x11], timeout_ms=3000)


def test_connection(device, pins=p1.PINS_DEFAULT, on_status=None):
    """Connectivity check: wake the bus and try an identity request."""
    on_status = on_status or (lambda m: None)
    with D2Connection(device, pins) as conn:
        on_status("Waking bus...")
        d2.bootloader.wake_up(conn.can)
        time.sleep(0.2)
        on_status("Trying an identity request...")
        try:
            vin = d2.request.process(conn.can, d2.messages.ECU.CEM, [0xB9, 0xFB], timeout_ms=1500)
            return {"ok": True, "vin_raw": vin}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# CAN tab: watch the bus and send your own frames
# ---------------------------------------------------------------------------

def parse_frame_text(id_text, data_text):
    """('7E0', '02 10 03') -> (can_id, bytes). Raises ValueError in plain words."""
    t = id_text.strip().lower().removeprefix("0x")
    if not t:
        raise ValueError("Type a CAN ID (hex), e.g. 000FFFFE.")
    try:
        can_id = int(t, 16)
    except ValueError:
        raise ValueError(f"'{id_text}' isn't a hex CAN ID.") from None
    if can_id > 0x1FFFFFFF:
        raise ValueError("A CAN ID is at most 1FFFFFFF (29 bits).")
    raw = data_text.replace(",", " ").replace("0x", " ").replace("0X", " ").split()
    if len(raw) == 1 and len(raw[0]) > 2:          # '7A9C0002' typed without spaces
        if len(raw[0]) % 2:
            raise ValueError("Data has an odd number of hex digits.")
        raw = [raw[0][i:i + 2] for i in range(0, len(raw[0]), 2)]
    try:
        data = bytes(int(b, 16) for b in raw)
    except ValueError:
        raise ValueError("Data must be hex bytes, e.g. 7A 9C 00 02.") from None
    if len(data) > 8:
        raise ValueError(f"A CAN frame holds at most 8 data bytes (you typed {len(data)}).")
    return can_id, data


class BusSession:
    """Holds the adapter open: receives every frame on HS (and MS when the
    pins allow) and sends what's queued. All calls except run() are thread-safe."""

    def __init__(self, device, pins=p1.PINS_DEFAULT, with_ms=True):
        import queue as _queue
        self.device, self.pins, self.with_ms = device, pins, with_ms
        self._out = _queue.Queue()
        self._repeat = {}          # key -> [period_s, next_t, bus, frame]
        self.ms_error = None

    def send(self, can_id, data, extended=True, bus="HS"):
        self._out.put(("once", bus, CanFrame(can_id, data, extended)))

    def repeat(self, key, can_id, data, period_ms, extended=True, bus="HS"):
        self._out.put(("repeat", key, bus, CanFrame(can_id, data, extended), max(1, period_ms) / 1000.0))

    def stop_repeat(self, key=None):
        self._out.put(("stop", key))

    def run(self, on_frames, should_stop, on_status=None):
        """on_frames([(t, bus, 'RX'|'TX', can_id, data, extended)]) is called in batches."""
        import queue as _queue
        on_status = on_status or (lambda m: None)
        with D2Connection(self.device, self.pins, pass_all=True, with_ms=self.with_ms, ms_pass_all=True) as conn:
            self.ms_error = conn.ms_error
            buses = {"HS": conn.can}
            if conn.ms is not None:
                buses["MS"] = conn.ms
            on_status("Connected: " + " + ".join(buses) + " bus" + ("es" if len(buses) > 1 else "")
                      + (f" (MS not opened: {conn.ms_error})" if conn.ms_error and self.with_ms else ""))
            t0 = time.perf_counter()
            while not should_stop():
                batch = []
                now = time.perf_counter()
                while True:
                    try:
                        job = self._out.get_nowait()
                    except _queue.Empty:
                        break
                    if job[0] == "once":
                        self._tx(buses, job[1], job[2], batch, t0, on_status)
                    elif job[0] == "repeat":
                        _k, key, bus, frame, period = job
                        self._repeat[key] = [period, now, bus, frame]
                    elif job[0] == "stop":
                        if job[1] is None:
                            self._repeat.clear()
                        else:
                            self._repeat.pop(job[1], None)
                for rep in self._repeat.values():
                    if now >= rep[1]:
                        self._tx(buses, rep[2], rep[3], batch, t0, on_status)
                        rep[1] = max(rep[1] + rep[0], now)
                wait = 5 if self._repeat else 20
                for name, ch in buses.items():
                    for f in ch.receive(max_frames=64, timeout_ms=wait if name == "HS" else 0):
                        batch.append((time.perf_counter() - t0, name, "RX", f.can_id, f.data, f.extended))
                if batch:
                    on_frames(batch)
            on_status("Disconnected.")

    @staticmethod
    def _tx(buses, bus, frame, batch, t0, on_status):
        ch = buses.get(bus)
        if ch is None:
            on_status(f"Can't send on {bus}: that bus isn't open.")
            return
        try:
            ch.send(frame)
        except Exception as exc:  # shown, but the session keeps listening
            on_status(f"Send failed: {exc}")
            return
        batch.append((time.perf_counter() - t0, bus, "TX", frame.can_id, frame.data, frame.extended))


# ---------------------------------------------------------------------------
# Adapter timing-quality probe (passive) -- first go/no-go for a CEM crack
# ---------------------------------------------------------------------------

def timing_steadiness_test(device, pins=p1.PINS_DEFAULT, on_status=None,
                           should_stop=None, seconds=8):
    """Measure how fine-grained and steady the adapter's RX timestamps are.

    PASSIVE: it only listens to the HS bus and does arithmetic. Nothing is sent
    to any module, so it is safe to run with the car's ignition on. It answers
    the first question for a Mongoose-only CEM timing crack -- can the adapter
    time events finely enough at all -- and returns timing_probe.summarize()'s
    dict (numbers + a plain verdict). It does NOT touch the CEM.
    """
    from . import timing_probe
    on_status = on_status or (lambda m: None)
    should_stop = should_stop or (lambda: False)
    samples = []
    on_status("Listening to the bus (nothing is sent)...")
    with D2Connection(device, pins, pass_all=True, with_ms=False) as conn:
        deadline = time.monotonic() + max(2, seconds)
        last_note = 0.0
        while time.monotonic() < deadline and not should_stop():
            for cid, ts in conn.can.receive_timed(max_frames=64, timeout_ms=50):
                samples.append((cid, ts))
            now = time.monotonic()
            if now - last_note > 1.0:
                last_note = now
                on_status(f"Listening... {len(samples):,} frames, "
                          f"{max(0, deadline - now):.0f}s left")
    result = timing_probe.summarize(samples)
    on_status(result.get("message", "Done."))
    return result


# ---------------------------------------------------------------------------
# Passive CAN capture (listen only) -- used by the sniffer script
# ---------------------------------------------------------------------------

class CaptureSession:
    def __init__(self, device, pins=p1.PINS_DEFAULT):
        self.device = device
        self.pins = pins
        self.frames = []  # (elapsed, can_id, data)

    def run(self, on_frame=None, on_status=None, should_stop=None, seconds=30.0):
        on_frame = on_frame or (lambda *a: None)
        on_status = on_status or (lambda *a: None)
        should_stop = should_stop or (lambda: False)
        self.frames = []
        with D2Connection(self.device, self.pins, pass_all=True) as conn:
            on_status("Listening (nothing is sent to the car).")
            start = time.time()
            while True:
                if should_stop():
                    on_status("Stopped.")
                    break
                if seconds is not None and (time.time() - start) >= seconds:
                    on_status("Finished (time limit).")
                    break
                for frame in conn.can.receive(max_frames=32, timeout_ms=200):
                    elapsed = time.time() - start
                    self.frames.append((elapsed, frame.can_id, frame.data))
                    on_frame(elapsed, frame.can_id, frame.data)
        return self.frames

    def save_csv(self, path):
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["time_s", "can_id_hex", "data_hex"])
            for elapsed, can_id, data in self.frames:
                w.writerow([f"{elapsed:.3f}", f"{can_id:X}", " ".join(f"{b:02X}" for b in data)])
        return len(self.frames)


# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------

class LoggerSession:
    """Live D2 logging: register parameters, then poll them repeatedly.

    Port of D2LoggerImpl: unregister all, register each address, then each poll
    sends requestMemory and splits the returned bytes per parameter.
    """

    def __init__(self, device, parameters, pins=p1.PINS_DEFAULT):
        self.device = device
        self.pins = pins
        self.parameters = [p for p in parameters if p.enabled]
        self._pending = None            # new list to register, set from the UI thread
        self._pending_lock = threading.Lock()
        self.polls = 0                  # successful polls so far (UI works out the rate)

    @staticmethod
    def _signature(params):
        return [(p.name, p.addr, p.size) for p in params]

    def set_parameters(self, parameters):
        """Change what is polled while connected. The poll loop re-registers
        the new list with the ECU before its next read (no reconnect). Returns
        True if anything the ECU needs to know changed."""
        new = [copy.copy(p) for p in parameters if p.enabled]
        with self._pending_lock:
            current = self._pending if self._pending is not None else self.parameters
            if self._signature(new) == self._signature(current):
                # Same addresses: just pick up new scaling / names at once.
                if self._pending is None:
                    self.parameters = new
                else:
                    self._pending = new
                return False
            self._pending = new
            return True

    def _take_pending(self):
        with self._pending_lock:
            new, self._pending = self._pending, None
            return new

    # Matches the old Logger::logFunction(): a fixed 50 ms schedule, and up to
    # 10 failed reads in a row are tolerated before giving up.
    POLL_PERIOD_S = 0.050
    MAX_ERRORS = 10

    def csv_header(self):
        """Gordon's datalog format (his reference file, 2026-12-08):
        "Time (s)", then "name (unit)" per parameter -- just "name" when it
        has no unit (flags, raw addresses). No trailing comma."""
        return ["Time (s)"] + [f"{p.name} ({p.shown_unit})" if p.shown_unit.strip() else p.name
                               for p in self.parameters]

    @staticmethod
    def csv_row(t_s, values):
        # Time with 4 decimals (0.3391, 95.8500); values like C++ iostream's
        # default, 6 significant digits (8044.99, 115835, 2.29007e-07).
        return [f"{t_s:.4f}"] + [f"{v:g}" for v in values]

    def run(self, on_values=None, on_status=None, should_stop=None,
            csv_control=None):
        """Connect, register parameters, then poll live values until stopped.

        `on_values(dict)` is called each poll with {name: real_value}.
        `csv_control()` returns the CSV path to record to right now, or None to
        not record. It is checked every poll, so the UI can start/stop recording
        mid-session (Start/Stop Logging) without disconnecting.
        """
        on_values = on_values or (lambda vals: None)
        on_status = on_status or (lambda m: None)
        should_stop = should_stop or (lambda: False)
        csv_control = csv_control or (lambda: None)

        current_csv = None
        csv_file = None
        writer = None

        def switch_csv(path):
            nonlocal current_csv, csv_file, writer
            if path == current_csv:
                return
            if csv_file is not None:
                csv_file.close()
                csv_file = None
                writer = None
            current_csv = path
            if path:
                csv_file = open(path, "w", newline="", encoding="utf-8")
                writer = csv.writer(csv_file, lineterminator="\n")   # LF, like his reference file
                writer.writerow(self.csv_header())

        try:
            with self._open() as conn:
                on_status("Registering parameters with the ECU...")
                self._register(conn.can)
                on_status("Connected. Reading live values.")
                start = time.monotonic()
                tick = 0
                errors = 0
                last_error = None
                while not should_stop():
                    # A parameter change from the UI: re-register, but never in
                    # the middle of a CSV (its header names the old columns).
                    if writer is None and self._pending is not None:
                        new = self._take_pending()
                        if new is not None:
                            on_status(f"Updating the ECU's list: {len(new)} parameter(s)...")
                            self.parameters = new
                            self._register(conn.can)
                            on_status("Connected. Reading live values.")
                    try:
                        # The old loop cleared both buffers before every read.
                        conn.can.clear_rx()
                        conn.can.clear_tx()
                        raw_values = self._poll(conn.can)
                    except Exception as exc:
                        errors += 1
                        last_error = exc
                        on_status(f"Read failed ({errors}/{self.MAX_ERRORS}): {exc}")
                        if errors >= self.MAX_ERRORS:
                            raise RuntimeError(
                                f"Lost contact with the ECU: {self.MAX_ERRORS} reads failed "
                                f"in a row (last error: {last_error})") from exc
                    else:
                        if errors:
                            on_status("Connected. Reading live values.")
                        errors = 0
                        self.polls += 1
                        t = self._when(time.monotonic() - start)
                        params = self.parameters
                        values = {}
                        for i, param in enumerate(params):
                            raw = raw_values[i] if i < len(raw_values) else 0
                            values[param.name] = param.format_value(raw)
                        on_values(values)
                        switch_csv(csv_control())
                        if writer:
                            writer.writerow(self.csv_row(t, [values[p.name] for p in params]))
                            csv_file.flush()
                    # Wait for the next 50 ms slot (no wait if we're behind).
                    delay = start + tick * self.POLL_PERIOD_S - time.monotonic()
                    tick += 1
                    if delay > 0:
                        time.sleep(delay)
                on_status("Disconnected.")
        finally:
            if csv_file is not None:
                csv_file.close()

    def _open(self):
        """The connection the poll loop runs on (D2 for the Volvo platforms)."""
        return D2Connection(self.device, self.pins)

    def _register(self, can):
        d2.request.process(can, d2.messages.ECU.ECM_ME, [0xAA, 0x00])  # unregister all
        for param in self.parameters:
            b1 = (param.addr >> 16) & 0xFF
            b2 = (param.addr >> 8) & 0xFF
            b3 = param.addr & 0xFF
            d2.request.process(
                can, d2.messages.ECU.ECM_ME, [0xAA, 0x50], [b1, b2, b3, param.size & 0xFF]
            )

    def _poll(self, can):
        return self._split(d2.request.process(can, d2.messages.ECU.ECM_ME, [0xA6, 0xF0, 0x00], [0x01]))

    def _when(self, elapsed):
        """The time of the sample just polled, in seconds since the start."""
        return elapsed

    def _split(self, data):
        """The concatenated big-endian values, one raw number per parameter."""
        result = []
        idx = 0
        offset = 0
        value = 0
        for byte in data:
            if idx >= len(self.parameters):
                break
            param = self.parameters[idx]
            value += byte << ((param.size - offset - 1) * 8)
            offset += 1
            if offset >= param.size:
                result.append(value)
                idx += 1
                offset = 0
                value = 0
        while len(result) < len(self.parameters):
            result.append(0)
        return result


class FordLoggerSession(LoggerSession):
    """Mustang (Ford_S197) logging: same poll loop, CSV and UI as the Volvo
    logger, but each parameter is an OBD-II mode 01 PID or a Ford mode 22
    identifier asked for in turn (nodice/platforms/ford_s197.py). Read-only.
    NEVER TESTED on a car.

    A parameter the PCM refuses is reported once and then skipped (shown as 0);
    only a PCM that stops answering everything ends the session.
    """

    POLL_PERIOD_S = 0.0          # one request per parameter: just go round as fast as it answers

    def __init__(self, device, parameters, pins=p1.PINS_DEFAULT, on_status=None, obd_factory=None):
        super().__init__(device, parameters, pins=pins)
        self._obd_factory = obd_factory
        self._refused = set()
        self._say = on_status or (lambda m: None)

    def _open(self):
        from .platforms import ford_s197
        return ford_s197.LogConnection(self.device, self.pins, obd_factory=self._obd_factory)

    def _register(self, can):
        self._refused = set()    # new list: give every parameter a fresh chance

    def _poll(self, can):
        from .platforms import ford_s197
        values, answered, last = [], 0, None
        for param in self.parameters:
            key = (param.addr, param.size)
            if key in self._refused:
                values.append(0)
                continue
            try:
                reply = can.obd.request(ford_s197.param_request(param.addr), timeout=0.5)
                values.append(ford_s197.param_value(param.addr, param.size, reply))
                answered += 1
            except obd.ObdError as exc:
                last = exc
                values.append(0)
                if "refused" in str(exc):
                    self._refused.add(key)
                    self._say(f"{param.name}: the PCM doesn't have this one ({exc}); skipping it.")
            except ValueError as exc:
                last = exc
                values.append(0)
                self._refused.add(key)
                self._say(f"{param.name}: {exc}; skipping it.")
        if answered == 0 and last is not None and len(self._refused) < len(self.parameters):
            raise last
        if answered == 0:
            time.sleep(0.2)      # everything refused: don't spin
        return values


class SubaruLoggerSession(LoggerSession):
    """Subaru (Denso SH7058, CAN) logging over SSM: ask the stock ECU for each
    channel's bytes with the SSM "read addresses" command (0xA8), one request
    per poll for the whole enabled set, and split the reply per channel (see
    nodice/platforms/subaru.py). Same poll loop, CSV and UI as the Volvo
    logger. Needs NO kernel -- SSM runs in the stock ECU. Read-only.
    NEVER TESTED on a car.
    """

    POLL_PERIOD_S = 0.0          # one request per poll: go round as fast as it answers

    def __init__(self, device, parameters, pins=None, on_status=None, conn_factory=None):
        super().__init__(device, parameters, pins=pins)
        self._conn_factory = conn_factory
        self._say = on_status or (lambda m: None)

    def _open(self):
        from .platforms import subaru
        return subaru.LogConnection(self.device, self.pins, conn_factory=self._conn_factory)

    def _register(self, can):
        # SSM is stateless, but extended RAM channels only read on a ROM with the
        # read-addresses patch: check once here and turn off the ones it can't do.
        from .platforms import subaru
        try:
            subaru.enable_supported_extended(self.parameters, can.ssm, self._say)
        except Exception:  # noqa: BLE001 - never let the check stop logging
            pass

    def _poll(self, can):
        from .platforms import subaru
        items = subaru.log_items(self.parameters)
        if not items:
            return []
        data = can.ssm.read_addresses(items)
        return subaru.split_reply(self.parameters, data)


class _Edc17LogLink:
    """What LoggerSession.run needs from a connection: `.can` with
    clear_rx()/clear_tx(). Holds the KWP client that the poll reads through."""

    def __init__(self, conn):
        self._conn = conn
        self.client = conn.client
        self.channel = conn.channel
        self.can = self

    def clear_rx(self):
        # The TP2.0 link manages its own framing/state; clearing the raw
        # channel buffer is best-effort and not required for a KWP request.
        try:
            self.channel.clear_rx_buffer()
        except Exception:
            pass

    def clear_tx(self):
        pass


class _Edc17LogConnection:
    """Context manager: opens the EDC17 engine ECU over VAG TP2.0 for logging
    and starts a KWP2000 diagnostic session. NEVER TESTED on a car."""

    def __init__(self, device, pins=None):
        self._cc = ClientConnection(device, "VAG", pins=pins)

    def __enter__(self):
        conn = self._cc.__enter__()
        if hasattr(conn.client, "start_session"):
            try:
                conn.client.start_session()
            except Exception:
                pass
        return _Edc17LogLink(conn)

    def __exit__(self, *exc):
        return self._cc.__exit__(*exc)


class Edc17LoggerSession(LoggerSession):
    """Bosch EDC17 (VAG) logging over TP2.0: read each channel's RAM address
    with KWP2000 Read Memory By Address (0x23), one request per channel, and
    assemble the bytes little-endian (TriCore). Same poll loop, CSV and UI as
    the Volvo logger. Read-only. NEVER TESTED on a car.

    Some EDC17 variants restrict 0x23 at runtime; an address the ECU refuses is
    reported once and then shown as 0, like the Ford logger. Only an ECU that
    stops answering everything ends the session.
    """

    POLL_PERIOD_S = 0.0          # one request per channel: go round as fast as it answers

    def __init__(self, device, parameters, pins=None, on_status=None):
        super().__init__(device, parameters, pins=pins)
        self._refused = set()
        self._say = on_status or (lambda m: None)

    def _open(self):
        return _Edc17LogConnection(self.device, self.pins)

    def _register(self, can):
        self._refused = set()    # new list: give every channel a fresh chance

    def _poll(self, can):
        values, answered, last = [], 0, None
        for param in self.parameters:
            key = (param.addr, param.size)
            if key in self._refused:
                values.append(0)
                continue
            try:
                raw = can.client.read_memory_by_address(param.addr, param.size)
            except kwp_proto.KwpError as exc:
                # A negative response (e.g. serviceNotSupported, requestOutOfRange)
                # is permanent for this address: skip it from now on, like a PID
                # the ECU doesn't have. Likely for a wrong (tentative) address.
                last = exc
                values.append(0)
                self._refused.add(key)
                self._say(f"{param.name}: the ECU refused this address ({exc}); skipping it.")
                continue
            except Exception as exc:  # noqa: BLE001 - transient (timeout/transport)
                # Don't permanently drop a good channel over a bus hiccup; let
                # the run loop count it toward its own retry limit.
                last = exc
                values.append(0)
                continue
            # KWP returns the memory bytes in address order; TriCore is
            # little-endian, so the low byte comes first.
            value = 0
            for i, byte in enumerate(raw[:param.size]):
                value |= byte << (8 * i)
            values.append(value)
            answered += 1
        if answered == 0:
            if self.parameters and all((p.addr, p.size) in self._refused for p in self.parameters):
                raise RuntimeError(
                    "The ECU refused every channel. Read Memory By Address (0x23) may be "
                    "restricted on this EDC17, or the addresses are wrong for this software.")
            if last is not None:
                raise last       # transient: the run loop retries up to MAX_ERRORS
        return values


class _UdsLogConnection:
    """Context manager: opens a UDS platform's engine ECU (module 0x10) for
    logging, enters the extended diagnostic session, and unlocks security access
    with the car's PIN if one was supplied (RAM logging reads 0x23, which a Volvo
    UDS ECU normally gates behind security). NEVER TESTED on a car."""

    def __init__(self, device, platform, pins=None, security=None, on_status=None):
        self._cc = ClientConnection(device, platform, pins=pins, ecu=0x10)
        self._platform = platform
        self._security = security
        self._say = on_status or (lambda m: None)

    def __enter__(self):
        conn = self._cc.__enter__()
        if hasattr(conn.client, "session"):
            try:
                conn.client.session(0x03)        # extended diagnostic session
            except Exception:
                pass
        _uds_security_unlock(conn.client, self._platform, self._security, self._say)
        return _Edc17LogLink(conn)               # holds client+channel; protocol-agnostic

    def __exit__(self, *exc):
        return self._cc.__exit__(*exc)


class UdsLoggerSession(LoggerSession):
    """Logging on the Volvo/Ford/Haval UDS platforms (P1_UDS, P2_UDS, P3, SPA,
    Ford_UDS, Haval_UDS). Reads each channel's RAM address with UDS Read Memory
    By Address (0x23) -- the same read command the old tool used -- one request
    per channel, assembled big-endian. Same poll loop, CSV and UI as the Volvo
    logger. Read-only. NEVER TESTED on a car.

    The old tool's UDSLoggerImpl batched channels into a dynamic data identifier
    (define with 0x2C, read with 0x22); per-channel 0x23 reads the same
    addresses more simply and reuses the read path already traced against the
    old tool. An address the ECU refuses is reported once and then shown as 0;
    only an ECU that refuses everything ends the session.
    """

    POLL_PERIOD_S = 0.0

    def __init__(self, device, parameters, pins=None, platform="P3", on_status=None,
                 security=None):
        super().__init__(device, parameters, pins=pins)
        self._platform = platform
        self._security = security
        self._refused = set()
        self._needs_unlock = False
        self._say = on_status or (lambda m: None)

    def _open(self):
        return _UdsLogConnection(self.device, self._platform, self.pins,
                                 security=self._security, on_status=self._say)

    def _register(self, can):
        self._refused = set()
        self._needs_unlock = False

    def _poll(self, can):
        values, answered, last = [], 0, None
        for param in self.parameters:
            key = (param.addr, param.size)
            if key in self._refused:
                values.append(0)
                continue
            try:
                raw = can.client.read_memory_by_address(param.addr, param.size,
                                                         addr_bytes=4, size_bytes=2)
            except uds_proto.UdsError as exc:
                last = exc
                values.append(0)
                self._refused.add(key)
                if exc.needs_unlock:
                    self._needs_unlock = True
                    self._say(f"{param.name}: the ECU needs a security unlock (its PIN) to read "
                              f"this address. {exc.advice} Skipping it.")
                else:
                    tail = f" {exc.advice}" if exc.advice else ""
                    self._say(f"{param.name}: the ECU refused this address ({exc}).{tail} Skipping it.")
                continue
            except Exception as exc:  # noqa: BLE001 - transient (timeout/transport)
                last = exc
                values.append(0)
                continue
            value = int.from_bytes(bytes(raw[:param.size]).rjust(param.size, b"\x00"), "big")
            values.append(value)
            answered += 1
        if answered == 0:
            if self.parameters and all((p.addr, p.size) in self._refused for p in self.parameters):
                if self._needs_unlock:
                    raise RuntimeError(
                        "The ECU refused every channel because it needs a security unlock (its "
                        "PIN) before it will read memory. NoDiCE does not send the PIN while "
                        "logging yet, so logging RAM on this ECU needs the PIN step wired in (and "
                        "the PIN itself).")
                raise RuntimeError(
                    "The ECU refused every channel. Read Memory By Address (0x23) may be "
                    "restricted on this ECU, or the addresses are wrong for this software.")
            if last is not None:
                raise last
        return values


class _ListenLink:
    """What LoggerSession.run needs from a connection: a `.can` with
    clear_rx()/clear_tx(). Wraps the listen-only D2 channel so the Haldex
    passive logger can drain broadcast frames through the same poll loop."""

    def __init__(self, conn):
        self._conn = conn
        self.can = conn.can


class _HaldexListenConnection:
    """Context manager: opens the HS bus in pass-all (listen) mode. Sends
    NOTHING to the car -- it only receives broadcast frames."""

    def __init__(self, device, pins=p1.PINS_DEFAULT):
        self._d2 = D2Connection(device, pins, pass_all=True, with_ms=False)

    def __enter__(self):
        return _ListenLink(self._d2.__enter__())

    def __exit__(self, *exc):
        return self._d2.__exit__(*exc)


class HaldexLoggerSession(LoggerSession):
    """Passive P1 Haldex (AWD / DEM) logging: listen to the HS CAN bus and
    decode the DEM's own 20 ms status broadcast (clutch pressure + status) plus
    the engine / brake / wheel context frames it reads. See
    nodice/platforms/haldex_p1.py for the channel catalogue.

    Purely passive: it sends nothing, so it can't disturb the AWD and is safe
    with the ignition on. NEVER TESTED on a car. Each channel keeps its last
    decoded value until a fresh frame for that CAN id arrives, so a slow frame
    doesn't flash to zero between polls."""

    POLL_PERIOD_S = 0.050

    def __init__(self, device, parameters, pins=p1.PINS_DEFAULT, on_status=None):
        super().__init__(device, parameters, pins=pins)
        self._latest = {}     # can_id -> most recent frame data
        self._last_raw = {}   # parameter name -> last decoded raw int
        self._say = on_status or (lambda m: None)

    def _open(self):
        return _HaldexListenConnection(self.device, self.pins)

    def _register(self, can):
        # Nothing to register with the car: we only listen.
        self._say("Listening to the HS bus (nothing is sent to the car).")

    def _poll(self, can):
        from .platforms import haldex_p1
        for frame in can.receive(max_frames=128, timeout_ms=10):
            self._latest[frame.can_id] = frame.data
        values = []
        for param in self.parameters:
            sig = haldex_p1.BY_NAME.get(param.name)
            raw = None
            if sig is not None:
                data = self._latest.get(sig.can_id)
                if data is not None:
                    raw = sig.extract(bytes(data))
            if raw is None:
                raw = self._last_raw.get(param.name, 0)
            else:
                self._last_raw[param.name] = raw
            values.append(raw)
        return values


class TcuLoggerSession(LoggerSession):
    """Live values of the automatic gearbox computer (TCM 0x6E), read-only: asks
    for each value with A5 <id> 01. See platforms/tcu_aw55.py. NEVER TESTED."""

    SLOW_S = 1.0          # how often to ask for slow values (fluid temperature)

    def __init__(self, device, parameters, pins=p1.PINS_DEFAULT, on_status=None):
        super().__init__(device, parameters, pins=pins)
        self._say = on_status or (lambda m: None)
        self._replies = {}    # A5 id -> its last reply
        self._asked = {}      # A5 id -> when
        self._last_raw = {}   # parameter name -> last known raw number

    @staticmethod
    def _ask(can, local_id):
        request_id, params = tcu_aw55.live_request(local_id)
        return d2.request.process(can, tcu_aw55.TCM, request_id, params, timeout_ms=500, trim=True)

    def _register(self, can):
        """Nothing to register; find out which values this TCU answers, so one
        it doesn't know can't end the whole log."""
        known = [p for p in self.parameters if p.name in tcu_aw55.BY_NAME]
        missing, why = set(), None
        self._replies.clear(); self._asked.clear()
        for local_id in dict.fromkeys(i for p in known for i in tcu_aw55.BY_NAME[p.name].ids):
            try:
                self._replies[local_id] = self._ask(can, local_id)
            except (RuntimeError, d2.errors.D2Error) as exc:
                missing.add(local_id); why = exc
        kept = [p for p in known if not missing.intersection(tcu_aw55.BY_NAME[p.name].ids)]
        if not kept:
            raise RuntimeError("The gearbox computer (TCM) didn't answer any of these values. Is this an automatic, "
                               f"with the ignition on? (Last error: {why})")
        dropped = [p.name for p in self.parameters if p not in kept]
        if dropped:
            self._say("This TCU doesn't have: " + ", ".join(dropped) + ". Logging the rest.")
        self.parameters = kept

    def _poll(self, can):
        now = time.monotonic()
        for local_id in dict.fromkeys(i for p in self.parameters for i in tcu_aw55.BY_NAME[p.name].ids):
            if local_id in tcu_aw55.SLOW_IDS and now - self._asked.get(local_id, -1e9) < self.SLOW_S:
                continue
            self._replies[local_id] = self._ask(can, local_id)
            self._asked[local_id] = now
        values = []
        for p in self.parameters:
            channel = tcu_aw55.BY_NAME[p.name]
            raw = channel.extract(*(self._replies[i] for i in channel.ids))
            if raw is not None:
                self._last_raw[p.name] = raw
            values.append(self._last_raw.get(p.name, 0))
        return values


def _all_of_kind(parameters, kind):
    """True when every enabled parameter is of this kind ("can" = Haldex, "tcu")."""
    enabled = [p for p in parameters if p.enabled]
    return bool(enabled) and all(getattr(p, "kind", "mem") == kind for p in enabled)


def logger_session(device, parameters, pins, platform=None, on_status=None, security=None):
    """The right Logger session for the selected platform. `security` carries the
    car's PIN so a UDS logger can unlock memory reads (0x23)."""
    if _all_of_kind(parameters, "can"):
        return HaldexLoggerSession(device, parameters, pins=pins, on_status=on_status)
    if _all_of_kind(parameters, "tcu"):
        return TcuLoggerSession(device, parameters, pins=pins, on_status=on_status)
    if platform is not None and registry.protocol(platform) == "subaru":
        return SubaruLoggerSession(device, parameters, pins=pins, on_status=on_status)
    if platform is not None and registry.protocol(platform) == "ford":
        return FordLoggerSession(device, parameters, pins=pins, on_status=on_status)
    if platform is not None and registry.protocol(platform) == "tp20":
        return Edc17LoggerSession(device, parameters, pins=pins, on_status=on_status)
    if platform is not None and registry.protocol(platform) == "uds":
        # UDS platforms read each channel with 0x23 (the old tool's read
        # command); NOT the D2 logger below, which speaks D2 a UDS ECU ignores.
        return UdsLoggerSession(device, parameters, pins=pins, platform=platform,
                                on_status=on_status, security=security)
    return LoggerSession(device, parameters, pins=pins)


def load_logger_parameters(path):
    return load_parameters(path)


# ---------------------------------------------------------------------------
# Memory read / dump
# ---------------------------------------------------------------------------

class _Steps:
    """Status messages with step numbers, e.g. "Step 2/5: Entering bootloader"."""

    def __init__(self, on_status, total):
        self.on_status, self.total, self.n = on_status, total, 0

    def __call__(self, text):
        self.n += 1
        self.on_status(f"Step {self.n}/{self.total}: {text}")


def _sleep_buses(conn, on_status):
    on_status("Putting the CAN bus" + ("es (HS + MS)" if conn.ms else " (HS)") + " to sleep...")
    d2.bootloader.fall_asleep(conn.buses)


# The dashboard (DIM) is still starting up right after the wakeup, and a clock
# message sent in the same instant can be ignored (the old tool did exactly
# that, and clocks were sometimes left wrong). So wait for it, then send the
# time a few times; repeating it is harmless.
CLOCK_SETTLE_S = 1.5
CLOCK_REPEATS = 3
CLOCK_GAP_S = 0.5


def _no_ms_reason(conn):
    why = conn.ms_error or "the MS (body) bus wasn't opened"
    if why == "HS is already using pins 3+11":
        why = ("the CAN pins are set to 3 + 11, which is the dashboard's MS bus. Set Connection > "
               "CAN pins to Default or 6 + 14")
    return why


def set_dim_clock(conn, on_status, settle=CLOCK_SETTLE_S):
    """Send the PC's local time to the dashboard clock on the MS bus. Returns
    True if sent, False (with a plain message) if the MS bus isn't open."""
    if conn.ms is None:
        on_status("Couldn't set the dashboard clock: " + _no_ms_reason(conn) + ".")
        return False
    time.sleep(settle)
    try:
        for i in range(CLOCK_REPEATS):
            if i:
                time.sleep(CLOCK_GAP_S)
            now = time.localtime()
            conn.ms.send_many(d2.messages.set_dim_time(now.tm_hour, now.tm_min))
    except Exception as exc:
        on_status(f"Couldn't set the dashboard clock ({exc}).")
        return False
    on_status(f"Set the dashboard clock to {now.tm_hour:02d}:{now.tm_min:02d}.")
    return True


def _wake_buses(conn, on_status):
    """Always runs at the end, success or failure.

    Same as the old tool's Finish state: WakeUpFinish (0xFF 0xC8 on every
    bus), then SetDIMTime (clock message to the DIM on the 125k MS bus).
    """
    try:
        d2.bootloader.wake_up(conn.buses)
        on_status("Woke the CAN bus" + ("es (HS + MS)." if conn.ms else " (HS)."))
    except Exception as exc:
        on_status(f"Couldn't send the wakeup ({exc}). Use Flasher > Wake buses.")
    set_dim_clock(conn, on_status)


# Record every CAN frame of each Read / Flash (Settings can turn it off).
RECORD_TRAFFIC = True
# A whole read sends millions of frames (~380 MB of log). Reads keep the start
# and the last frames before the end (or the error); flashes keep everything.
READ_LOG_FRAMES = 50000
last_traffic_log = None   # path of the newest one, for the UI to point at


def _new_recorder(kind, max_frames=None):
    global last_traffic_log
    if not RECORD_TRAFFIC:
        return None
    try:
        rec = TrafficRecorder(kind, max_frames=max_frames)
    except OSError:
        return None          # never let logging stop a read or flash
    last_traffic_log = rec.path
    return rec


def _is_me9_sbl(sbl):
    return sbl is not None and sbl.call == p1.ME9_SBL_ADDRESS


# ME9 reads use running sums (about half the requests); off = the old one-byte method.
FAST_READ = True


def _sbl_read(can, ecu_addr, sbl, start, size, on_progress, should_stop, on_status):
    """Read with the running SBL, using the read command that SBL has.

    The P1 ME9.0 SBL has no 0xBC read command and neither has the P2 ME7 one,
    so both read with set-address (0x9C) + checksum (0xB4).
    """
    if _is_me9_sbl(sbl) or me7.is_loader(sbl):
        reader = d2.bootloader.read_memory_fast if FAST_READ else d2.bootloader.read_memory_checksum
        return reader(can, ecu_addr, start, size, on_progress, should_stop, on_status)
    return d2.bootloader.read_memory_me7(can, ecu_addr, start, size, on_progress, should_stop)


def resolve_sbl(ecu_addr, sbl_path, platform=None):
    """The SBL to use: the one picked in the UI, else NoDiCE's built-in one for that ECU."""
    if platform is None or platform == registry.DEFAULT:
        return sbl_path or p1.default_sbl_path(ecu_addr)
    return sbl_path or (me7.SBL_PATH if me7.is_me7(platform, ecu_addr) else None)


# Loaders (secondary bootloaders) NoDiCE bundles for the UDS platforms, so a
# flash needs no external .vbf -- as the old tool did (it carried these blobs
# itself). P3 has two, by engine, exactly as the old tool did (its "denso_p3"
# and "me9_p3" loaders): the Denso ECM loader (P3_3_2_SBL in the old source)
# and the ME9 ECM loader (P3_ME9_SBL). LICENCE: these blobs came from the old
# (unlicensed) tool's source; fine for Gordon's own use, but flag their
# provenance before NoDiCE is published. Other UDS platforms bundle none --
# the old tool carried no loader blob for them either (they were VBF-file
# driven), so the user supplies one.
P3_DENSO_SBL_PATH = os.path.join(os.path.dirname(p1.ME9_SBL_PATH), "p3_denso_sbl.vbf")
P3_ME9_SBL_PATH = os.path.join(os.path.dirname(p1.ME9_SBL_PATH), "p3_me9_sbl.vbf")


def default_uds_loader(platform, ecu_addr=None, variant=None):
    """The bundled loader .vbf for a UDS flash on this platform, or None.

    P3 gets a bundled loader by engine, so a P3 flash works end to end with no
    external file (the old tool's behaviour): `variant` "me9" picks the ME9 ECM
    loader, anything else the Denso one (the default). A loader picked in the UI
    still overrides this. Other UDS platforms return None (no bundled loader)."""
    if platform == "P3":
        path = P3_ME9_SBL_PATH if str(variant).lower() == "me9" else P3_DENSO_SBL_PATH
        return path if os.path.exists(path) else None
    return None


def checksum_rules(platform=None, ecu_addr=p1.ECM_ADDRESS):
    """The module that knows this ECU's checksums (all have the same functions)."""
    if platform is not None and registry.protocol(platform) == "subaru":
        from . import checksums_subaru
        return checksums_subaru.rules
    return checksums_me7 if me7.is_me7(platform, ecu_addr) else checksums


def whole_flash(platform=None, ecu_addr=p1.ECM_ADDRESS):
    """(regions, file size) of a "whole flash" read, or None when NoDiCE doesn't know this ECU's."""
    if me7.is_me7(platform, ecu_addr):
        return list(me7.flash_regions()), me7.FULL      # half of that when it turns out to have 512 KB
    if platform is None or platform == registry.DEFAULT:
        return list(p1.ME9_FLASH_REGIONS), p1.ME9_FULL_IMAGE_SIZE
    return None


def loader_problem(platform, ecu_addr, sbl_path=None, fast=False):
    """Why this read or flash must not start with this loader, or None.

    NoDiCE's built-in loaders (Volvo's and its own fast one) are code for the
    P1 ME9.0. Other ECUs have another processor and memory layout, so they
    must never be sent either one.
    """
    if platform is None or platform == registry.DEFAULT:
        return None
    name = registry.label(platform)
    if fast:
        return (f"NoDiCE's fast loader only works on the P1 ME9.0 engine ECU, not on {name}. "
                "Nothing was sent to the car.")
    if registry.protocol(platform) != "d2" or ecu_addr == tcu_aw55.TCM:
        return None                                     # no bootloader file is used there
    if me7.is_me7(platform, ecu_addr) and not sbl_path:
        return None
    if not sbl_path:
        return (f"NoDiCE has no built-in bootloader for this control unit on {name}. "
                "Pick a bootloader file made for this exact ECU under Advanced. Nothing was sent to the car.")
    if _is_me9_sbl(load_firmware(sbl_path)):
        return (f"The bootloader file under Advanced is for the P1 ME9.0, not for {name}. "
                "Pick one made for this exact ECU. Nothing was sent to the car.")
    return None


def _fit_me7_read(found, regions, image_size, image, on_status, on_progress):
    """What to read, now that the ECU's flash size is known. A 512 KB one has nothing above 0x7FFFF."""
    if found["blank"] or found["size"] is None:
        on_status("Careful: the software in this ECU isn't complete (a flash that didn't finish?). "
                  "This read isn't a backup to flash from.")
    if found["size"] != me7.SMALL:
        return regions, image_size, image
    fit = [(lo, min(hi, me7.SMALL)) for lo, hi in regions if lo < me7.SMALL]
    left_out = sum(hi - lo for lo, hi in regions) - sum(hi - lo for lo, hi in fit)
    if left_out:
        if not image_size:
            raise ValueError("This ECU has 512 KB of flash: there is nothing above 0x7FFFF.")
        on_progress(left_out)
    return fit, image_size and me7.SMALL, image[:me7.SMALL]


def _note_missing_buses(conn, on_status):
    if conn.ms_error:
        on_status(f"(MS bus not opened: {conn.ms_error}; using HS only)")


def dump_memory(device, ecu_addr, start, size, out_path,
                pins=p1.PINS_DEFAULT, sbl_path=None,
                on_status=None, on_progress=None, should_stop=None):
    """Read `size` bytes from `start` and save to `out_path`. Read-only."""
    return dump_regions(device, ecu_addr, [(start, start + size)], out_path, None,
                        pins, sbl_path, on_status, on_progress, should_stop)


def dump_regions(device, ecu_addr, regions, out_path, image_size=None,
                 pins=p1.PINS_DEFAULT, sbl_path=None,
                 on_status=None, on_progress=None, should_stop=None, platform=None,
                 security=None):
    """Read one or more [start, end) regions in one bootloader session. Read-only.

    With `image_size`, the file is that big, each region sits at its own
    address and everything not read is 0xFF (a "whole flash" read). Without
    it, the regions are saved one after another.

    Same sequence as the old D2ReaderME7 / D2FlasherImpl: sleep the buses,
    start the primary bootloader, upload + start the secondary bootloader
    (built-in P1 ME9.0 one unless another is chosen), read, and ALWAYS wake
    the buses at the end. The ME9.0 SBL reads byte by byte with 0x9C + 0xB4
    (it has no 0xBC); other SBLs use 0xBC; no SBL = checksum read via the PBL.

    On a UDS/KWP platform (`platform` set to a non-D2 one) the read instead
    uses the standard upload service -- NEVER TESTED on a car.
    """
    if ecu_addr == tcu_aw55.TCM:             # read while it runs, never through a bootloader
        return read_tcu(device, regions, out_path, image_size, pins=pins, on_status=on_status,
                        on_progress=on_progress, should_stop=should_stop, platform=platform)["bytes"]
    on_status = on_status or (lambda m: None)
    on_progress = on_progress or (lambda n: None)
    should_stop = should_stop or (lambda: False)

    if platform is not None and registry.protocol(platform) == "ford":
        from .platforms import ford_s197
        raise ford_s197.NotBuiltYet(ford_s197.NOT_BUILT_TEXT)   # before any car traffic
    if platform is not None and registry.protocol(platform) == "subaru":
        from .platforms import subaru
        data = subaru.read_regions(device, regions, image_size=image_size, pins=pins,
                                   on_status=on_status, on_progress=on_progress,
                                   should_stop=should_stop)
        with open(out_path, "wb") as fh:
            fh.write(data)
        return data
    if platform is not None and registry.protocol(platform) != "d2":
        return _client_read_regions(device, platform, ecu_addr, regions, out_path,
                                    image_size, pins, on_status, on_progress, should_stop,
                                    security=security)

    if problem := loader_problem(platform, ecu_addr, sbl_path):
        raise ValueError(problem)                       # before any car traffic
    sbl_path = resolve_sbl(ecu_addr, sbl_path, platform)
    sbl = load_firmware(sbl_path) if sbl_path else None
    if me7.is_loader(sbl):
        for lo, hi in regions:
            if problem := me7.range_problem(lo, hi - lo):
                raise ValueError(problem)
    if _is_me9_sbl(sbl):
        for lo, hi in regions:
            problem = p1.me9_sbl_range_problem(lo, hi - lo)
            if problem:
                raise ValueError(problem)   # before touching the car
    rec = _new_recorder("Read", max_frames=READ_LOG_FRAMES)
    on_status = noting(rec, on_status)
    step = _Steps(on_status, (4 if sbl else 3) + len(regions))
    image = bytearray(b"\xFF" * image_size) if image_size else bytearray()

    try:
        with D2Connection(device, pins, with_ms=True, recorder=rec) as conn:
            can = conn.can
            _note_missing_buses(conn, on_status)
            try:
                step("Putting the network to sleep")
                _sleep_buses(conn, on_status)
                step(f"Entering the bootloader of ECU 0x{ecu_addr:02X}")
                d2.bootloader.start_pbl(can, ecu_addr, on_status)

                if sbl is not None:
                    where = ", ".join(f"0x{a:X}" for a, _ in sbl.chunks)
                    step(f"Uploading the secondary bootloader ({os.path.basename(sbl_path)} -> {where})")
                    d2.bootloader.transfer_data(can, ecu_addr, sbl.chunks, None, on_status)
                    if sbl.call:
                        on_status(f"Starting the secondary bootloader at 0x{sbl.call:X}...")
                        d2.bootloader.start_routine(can, ecu_addr, sbl.call, on_status)
                if me7.is_loader(sbl):
                    regions, image_size, image = _fit_me7_read(
                        me7.look(can, ecu_addr, on_status), regions, image_size, image, on_status, on_progress)
                for lo, hi in regions:
                    if should_stop():
                        break
                    size = hi - lo
                    if sbl is not None:
                        step(f"Reading 0x{size:X} bytes from 0x{lo:X}")
                        data = _sbl_read(can, ecu_addr, sbl, lo, size, on_progress, should_stop, on_status)
                    else:
                        step(f"Reading 0x{size:X} bytes from 0x{lo:X} (checksum method, slow)")
                        data = d2.bootloader.read_memory_checksum(can, ecu_addr, lo, size, on_progress,
                                                                  should_stop, on_status)
                    if image_size:
                        image[lo:lo + len(data)] = data
                    else:
                        image += data

                with open(out_path, "wb") as fh:
                    fh.write(bytes(image))
                on_status(f"Saved {len(image)} bytes to {out_path}"
                          + (" (stopped early: the rest is 0xFF)" if should_stop() else ""))
            finally:
                step("Waking the network")
                _wake_buses(conn, on_status)
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()
    return len(image)


TCU_READ_TRIES = 3
TCU_BLOCKS = (64, 16, 5)      # bigger reads to try; the old tool only ever read 1 byte at a time


def _tcu_read_bytes(can, addr, size, tries=TCU_READ_TRIES, gearbox="aw55"):
    """`size` bytes at `addr` from the running TCU.

    AW55 uses A7 (3-byte address); the Aisin TF-80SC uses B4 21 34 with a
    4-byte address and only ever one byte at a time (see tcu_tf80)."""
    if gearbox == "tf80":
        request_id, params = tcu_tf80.read_request(addr, size)
    else:
        request_id, params = [0xA7], [(addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF, 1, size]
    for attempt in range(1, tries + 1):
        # The reply doesn't say its address: never take a late one for this one.
        can.clear_rx()
        try:
            data = d2.request.process(can, tcu_aw55.TCM, request_id, params, trim=size > 1)
            if len(data) < size or (size > 1 and len(data) != size):
                raise RuntimeError(f"it sent {len(data)} of {size} bytes")
            return data[:size]
        except (RuntimeError, d2.errors.D2Error) as exc:
            if attempt == tries:
                raise RuntimeError(f"The TCU didn't give the bytes at 0x{addr:X}: {exc}") from exc
            time.sleep(0.3)


def _tcu_read_region(can, lo, hi, data, on_progress, should_stop, on_status, gearbox="aw55"):
    """[lo, hi) from the running TCU, added to the empty bytearray `data` as it
    comes in. The AW55 (A7) starts with single bytes, like the old tool, then
    reads bigger pieces once one came back identical to its single bytes. The
    TF-80SC (B4) is only ever read one byte at a time, and its address 0 can't
    be read -- the old tool stored a 0 for it and began at 1."""
    if gearbox == "tf80":
        while lo + len(data) < hi and not should_stop():
            at = lo + len(data)
            if at == 0 and tcu_tf80.ZERO_UNREADABLE:   # address 0 can't be read; the old tool stored 0
                data += b"\x00"
            else:
                data += _tcu_read_bytes(can, at, 1, gearbox="tf80")
            on_progress(1)
        return
    piece = None                              # None = not decided yet
    while lo + len(data) < hi and not should_stop():
        at = lo + len(data)
        if piece is not None:
            got = _tcu_read_bytes(can, at, min(piece, hi - at))
        else:
            n = min(TCU_BLOCKS[0], hi - at)
            got = bytearray()
            while len(got) < n and not should_stop():
                got += _tcu_read_bytes(can, at + len(got), 1)
            if len(got) == TCU_BLOCKS[0] and len(set(got[:TCU_BLOCKS[-1]])) > 1:   # all-equal bytes prove nothing
                piece = 1
                for size in TCU_BLOCKS:
                    try:
                        if _tcu_read_bytes(can, at, size, tries=1) == bytes(got[:size]):
                            piece = size
                            break
                    except RuntimeError:
                        time.sleep(0.3)
                on_status(f"The TCU gives {piece} byte(s) at a time.")
        data += got
        on_progress(len(got))


def read_tcu(device, regions, out_path, image_size=None, pins=p1.PINS_DEFAULT,
             on_status=None, on_progress=None, should_stop=None, platform=None, gearbox="aw55"):
    """Read the automatic gearbox computer's memory to a file. Read-only: the
    TCU keeps running, no bootloader and no sleeping buses. NEVER TESTED.

    `gearbox` picks the read command: "aw55" (A7, the Aisin AW55-50/51) or
    "tf80" (B4, the Aisin TF-80SC fitted to later P2/P80/P3).

    A read that is stopped or fails keeps what it got (it can take hours), under
    a name that says so. Returns {"bytes" read, "path", "complete"}."""
    on_progress = on_progress or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    _tcu_platform_ok(platform)
    if any(not 0 <= lo < hi <= 0x1000000 for lo, hi in regions):
        raise ValueError("The TCU can only be read inside 0x0-0xFFFFFF.")
    rec = _new_recorder("Read", max_frames=READ_LOG_FRAMES)
    on_status = noting(rec, on_status or (lambda m: None))
    wanted, parts = sum(hi - lo for lo, hi in regions), []

    def save():
        got = sum(len(d) for _, d in parts)
        path = out_path
        if got < wanted:
            stem, ext = os.path.splitext(out_path)
            path = f"{stem}_INCOMPLETE{ext}"
        if image_size:
            image = bytearray(b"\xFF" * image_size)
            for lo, d in parts:
                image[lo:lo + len(d)] = d
        else:
            image = b"".join(d for _, d in parts)
        with open(path, "wb") as fh:
            fh.write(image)
        on_status(f"Saved 0x{got:X} bytes to {path}"
                  + ("" if got == wanted else f" (NOT a complete file: 0x{wanted:X} were asked for)"))
        return {"bytes": got, "path": path, "complete": got == wanted}

    try:
        try:
            with D2Connection(device, pins, recorder=rec) as conn:
                for lo, hi in regions:
                    if should_stop():
                        break
                    on_status(f"Reading 0x{hi - lo:X} bytes from 0x{lo:X} of the TCU")
                    parts.append((lo, bytearray()))
                    _tcu_read_region(conn.can, lo, hi, parts[-1][1], on_progress, should_stop, on_status,
                                     gearbox=gearbox)
        except Exception:
            if any(d for _, d in parts):
                save()                          # then say what went wrong
            raise
        return save()
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()


def _tcu_platform_ok(platform, flashing=False):
    """Reading the gearbox computer is for the Volvo D2 cars (P1/P2/P80).
    Flashing is built and checked only for the P1 Aisin AW55, so it stays
    P1-only: the later cars may carry a TF-80SC, which NoDiCE can read but not
    flash. Raises before any car traffic."""
    if platform is None:
        return
    if not registry.has_cap(platform, "tcu"):
        raise ValueError("NoDiCE's gearbox (TCU) support is for the Volvo D2 cars (P1, P2, P80), "
                         f"not {registry.label(platform)}.")
    if flashing and platform != "P1":
        raise ValueError("NoDiCE can only FLASH the P1 gearbox computer (the Aisin AW55). On "
                         f"{registry.label(platform)} it can read the gearbox but not flash it (the "
                         "gearbox may be a TF-80SC, which isn't built). Nothing was sent to the car.")


# ---------------------------------------------------------------------------
# Flash (writes!) -- with auto-backup first
# ---------------------------------------------------------------------------

def _me9_plan(firmware_path, base_address, start=None):
    """Chunks to write with the ME9.0 SBL, or ValueError explaining why not."""
    start = d2.bootloader.ME9_ERASE_ALL if start is None else start
    regions = p1.me9_regions_for(start)
    fw = load_firmware(firmware_path, base_address=base_address)
    if fw.source == "bin":
        with open(firmware_path, "rb") as fh:
            return p1.me9_flash_chunks(fh.read(), base_address, start)
    for write_offset, data in fw.chunks:
        problem = p1.me9_sbl_range_problem(write_offset, len(data))
        if problem:
            raise ValueError("Can't flash this file: " + problem)
    chunks = p1.cut_chunks(fw.chunks, regions)
    if chunks is None:
        want = " and ".join(f"0x{lo:X}-0x{hi - 1:X}" for lo, hi in regions)
        raise ValueError(f"This .vbf doesn't cover {want}. The bootloader erases all of that "
                         "first, so the file must fill all of it.")
    return chunks


def _generic_plan(firmware_path, base_address, start=None):
    """Other bootloaders: every block of the file, or (custom start) just the
    block that holds `start`, from there to its end."""
    chunks = load_firmware(firmware_path, base_address=base_address).chunks
    if start is None:
        return chunks
    for a, d in chunks:
        if a <= start < a + len(d):
            return [(start, bytes(d[start - a:]))]
    raise ValueError(f"The file has no data at 0x{start:X}.")


def _tcu_plan(firmware_path, base_address, start=None, sbl=None):
    """Blocks to write to the AW55 TCU (never its boot area), or ValueError."""
    if sbl is not None and sbl.call == p1.ME9_SBL_ADDRESS:
        raise ValueError("The bootloader under Advanced is the engine ECU's. Clear it to flash the TCU.")
    return tcu_aw55.flash_chunks(load_firmware(firmware_path, base_address=base_address), base_address, start)


def start_choices(ecu_addr, sbl_path=None, platform=None):
    """(label, address) presets for the Flash start-address dropdown.

    The built-in P1 ME9.0 SBL only erases at 0x020000 or 0x1E0000 (from its
    code). For any other bootloader the file decides (address None).
    Custom (a typed address) is always offered by the UI on top of these.
    """
    if ecu_addr == tcu_aw55.TCM:
        return [("0x008000 - whole program and maps (boot area left alone)", None)]
    try:
        sbl_path = resolve_sbl(ecu_addr, sbl_path, platform)
        sbl = load_firmware(sbl_path) if sbl_path else None
    except (OSError, ValueError):
        sbl = None
    if me7.is_loader(sbl):
        return list(me7.START_CHOICES)
    if _is_me9_sbl(sbl):
        return list(p1.ME9_START_CHOICES)
    return [("From the file (each block's own start)", None)]


def me9_read_loader(ecu_addr, regions, sbl_path=None):
    """Volvo's P1 ME9.0 loader as [(address, data)], for a read over Wireless.
    ValueError in plain English when it can't read these regions."""
    path = resolve_sbl(ecu_addr, sbl_path)
    sbl = load_firmware(path) if path else None
    if not _is_me9_sbl(sbl):
        raise ValueError("Over Wireless, NoDiCE only knows Volvo's own P1 ME9.0 bootloader. Clear the "
                         "bootloader file under Advanced, or pick Wired on the Connection page.")
    for lo, hi in regions:
        problem = p1.me9_sbl_range_problem(lo, hi - lo)
        if problem:
            raise ValueError(problem)
    return sbl.chunks


# How much of the start of a flash counts as boot area where NoDiCE doesn't know
# the ECU: a careful guess (ME7 has its boot code there, Infineon TriCore more of it).
BOOT_GUESS, BOOT_GUESS_TRICORE = 0x8000, 0x20000


def boot_area_in(platform, ecu_addr, regions):
    """The first part of these [start, end) regions that is, or may be, the ECU's boot area, or None."""
    if platform == registry.DEFAULT and ecu_addr == 0x7A:
        areas = [(0, 0x20000), (0x90000, 0xA0000)]
    elif platform is not None and registry.protocol(platform) == "subaru":
        from .platforms import subaru
        areas = [subaru.BOOT_AREA]           # the SH7058 two-stage boot loader (first 8 KB)
    else:
        areas = [(0, BOOT_GUESS)] + [(a, a + BOOT_GUESS_TRICORE) for a in (0x80000000, 0xA0000000)]
    for lo, hi in regions:
        for a, b in areas:
            if lo < b and hi > a:
                return max(lo, a), min(hi, b)
    return None


def flash_plan(ecu_addr, firmware_path, base_address=0, sbl_path=None, start=None, platform=None):
    """Check a flash before anything touches the car.

    Returns {"bytes", "regions", "me9", "me7", "checksum", "chunks", "sbl"} ("checksum" is the
    checksums.check() report for a P1 ME9.0 or ME7 .bin, else None); raises ValueError in plain English
    if the file can't be flashed with this bootloader.
    """
    sbl_path = resolve_sbl(ecu_addr, sbl_path, platform)
    sbl = load_firmware(sbl_path) if sbl_path else None
    me9 = _is_me9_sbl(sbl)
    if ecu_addr == tcu_aw55.TCM:
        chunks = _tcu_plan(firmware_path, base_address, start, sbl)
    elif me7.is_loader(sbl):
        chunks = me7.flash_chunks(firmware_path, base_address, start)
    elif me9:
        chunks = _me9_plan(firmware_path, base_address, start)
    else:
        chunks = _generic_plan(firmware_path, base_address, start)
    plan = {"chunks": chunks, "sbl": sbl, "bytes": sum(len(d) for _, d in chunks),
            "regions": [(a, a + len(d)) for a, d in chunks],
            "me9": me9, "me7": me7.is_loader(sbl), "checksum": None, "start": start,
            # The stock ME9.0 SBL answers F9 02 to anything but its two addresses.
            "expect_refusal": me9 and start is not None and start not in p1.ME9_ERASE_TARGETS}
    is_subaru = platform is not None and registry.protocol(platform) == "subaru"
    if (me9 or plan["me7"] or is_subaru) and \
            load_firmware(firmware_path, base_address=base_address).source == "bin":
        with open(firmware_path, "rb") as fh:
            data = fh.read()
        if is_subaru:
            from . import checksums_subaru
            plan["checksum"] = checksums_subaru.rules.check(data)
        else:
            plan["checksum"] = (checksums if me9 else checksums_me7).check(data)
    return plan


def flash_incomplete_reason(platform):
    """Why NoDiCE will NOT start a flash on this platform yet, or None if it will.

    A flash path that cannot complete must refuse BEFORE anything is erased or
    the ECU is unlocked -- a "never tested" label is not enough once the path
    erases (UDS) or unlocks (VAG). Says exactly what is missing.

    Only the non-D2 kinds are judged here; D2 (P1, and P2/P80 via loader_problem)
    is handled on its own path. When a path is completed, this returns None for
    it and the flash runs.
    """
    if platform is None:
        return None
    proto = registry.protocol(platform)
    if proto == "uds":
        # P3 is ungated at Gordon's request: it's his own tool and he sequences
        # the steps. The P3 flash still needs a loader to complete -- that is
        # enforced in flash_firmware with a clear "no loader" message before any
        # car traffic, not by refusing the whole platform here.
        if platform == "P3":
            return None
        return (f"Flashing {registry.label(platform)} isn't finished yet, so NoDiCE won't "
                "start it. It can unlock and erase a UDS ECU, but it can't yet load the ECU's "
                "secondary bootloader or run the valid-application check, so the write can't "
                "complete -- and starting would erase the ECU without being able to finish. "
                "Reading, logging and the PIN page work.\n\n"
                "Missing: a per-ECU secondary-bootloader (SBL) file. It has to come from VIDA "
                "or the ECU's software package; there's no way to supply one yet. This can't be "
                "finished here without that file.")
    if proto in ("tp20", "kwp"):
        return (f"Flashing {registry.label(platform)} isn't finished yet, so NoDiCE won't start "
                "it. It can unlock the ECU and knows the download sequence, but it can't yet "
                "Bosch-compress the image or write the internal checksums the ECU checks, so the "
                "write can't complete -- and starting would unlock and erase the ECU without "
                "being able to finish. Reading and logging work.\n\n"
                "Missing: the Bosch image compression and the per-ECU checksum step.")
    return None


def read_eeprom(device, platform, cal_id, out_path, pins=p1.PINS_DEFAULT,
                on_status=None, should_stop=None):
    """Read the external EEPROM (immobiliser/VIN/adaptation) and save it.
    Subaru only; refused for a CAL whose EEPROM wiring isn't traced. Read-only.
    """
    if platform is None or registry.protocol(platform) != "subaru":
        raise ValueError("EEPROM read is only available on the Subaru platform.")
    from .platforms import subaru
    data = subaru.read_eeprom(device, cal_id, pins=pins, on_status=on_status)
    with open(out_path, "wb") as fh:
        fh.write(data)
    return data


def write_eeprom(device, platform, cal_id, eeprom_path, out_backup_path=None,
                 pins=p1.PINS_DEFAULT, on_status=None):
    """Write an EEPROM image to the ECU's external EEPROM. WRITES -- the UI
    confirms first. Subaru only; refused for an untraced CAL. The kernel reads
    every byte back and this re-reads the whole chip to confirm. With
    `out_backup_path`, the ECU's current EEPROM is saved there first."""
    if platform is None or registry.protocol(platform) != "subaru":
        raise ValueError("EEPROM write is only available on the Subaru platform.")
    from .platforms import subaru
    data = load_firmware(eeprom_path)
    return subaru.write_eeprom(device, cal_id, data, pins=pins, on_status=on_status,
                               backup_path=out_backup_path)


def clone_ecu(device, platform, cal_id, firmware_path, eeprom_path,
              eeprom_backup_path=None, flash_backup_path=None,
              pins=p1.PINS_DEFAULT, on_state=None, on_status=None,
              on_progress=None, should_stop=None, allow_boot=False):
    """Write a clone (flash + EEPROM, read from a good ECU) onto the connected
    spare ECU. WRITES -- the UI confirms first. Subaru only; refused for an
    untraced CAL. Writes the EEPROM first (saving the spare's own EEPROM), then
    the flash; both are read back and verified."""
    if platform is None or registry.protocol(platform) != "subaru":
        raise ValueError("Cloning is only available on the Subaru platform.")
    from .platforms import subaru
    on_state = on_state or (lambda s: None)
    image = load_firmware(firmware_path)
    if len(image) != subaru.FLASH_SIZE:
        raise ValueError(
            f"A Subaru image must be the full {subaru.FLASH_SIZE} bytes (1 MB); "
            f"this file is {len(image)} bytes.")
    eeprom = load_firmware(eeprom_path)
    on_state("write")
    res = subaru.write_clone(device, cal_id, image, eeprom, pins=pins,
                             on_status=on_status, on_progress=on_progress,
                             should_stop=should_stop,
                             eeprom_backup_path=eeprom_backup_path,
                             flash_backup_path=flash_backup_path,
                             write_boot=allow_boot)
    on_state("done")
    return res


def flash_firmware(device, ecu_addr, firmware_path, out_backup_path=None,
                   base_address=0, pins=p1.PINS_DEFAULT, sbl_path=None,
                   on_state=None, on_status=None, on_progress=None, should_stop=None, start=None,
                   pause_point=None, platform=None, security=None, on_address=None,
                   loader_variant=None, allow_boot=False, recover=False):
    """Write firmware to the ECU. WRITES -- the UI confirms first.

    `recover=True` (Subaru only) runs the "Wait for power-up" recovery first:
    it catches an ECU that an interrupted flash left hung, then flashes.

    `on_address(addr)` is told the flash address being written as it goes
    (for the loading bar).

    `pause_point()` is called between write batches (the SBL is idle there:
    it just waits and keeps its own watchdog fed); it may block while the
    user has paused the flash.

    Same outline as the old D2FlasherImpl: sleep the buses, start the PBL,
    upload + start the SBL, erase, write + verify, and ALWAYS wake the buses
    and set the DIM clock at the end.

    With the built-in P1 ME9.0 SBL this follows what that SBL actually does
    (see protocols/d2/bootloader.py): one erase at 0x20000 wipes the whole
    program area, so the file must be a full 2 MB image; writing honours the
    SBL's busy signal and each region is verified by checksum.

    `out_backup_path`: if given, the regions are read back first (slow,
    byte by byte); None skips the backup.
    """
    on_state = on_state or (lambda s: None)
    on_status = on_status or (lambda m: None)
    on_progress = on_progress or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    if ecu_addr == tcu_aw55.TCM:
        _tcu_platform_ok(platform, flashing=True)       # flashing the gearbox is P1-only
        if out_backup_path:
            raise ValueError("Read the TCU first instead: its flash can't make a backup.")

    if platform is not None and registry.protocol(platform) == "ford":
        from .platforms import ford_s197
        raise ford_s197.NotBuiltYet(ford_s197.NOT_BUILT_TEXT)   # before any car traffic
    if platform is not None and registry.protocol(platform) == "subaru":
        from .platforms import subaru
        image = load_firmware(firmware_path)                    # checks size before car traffic
        if len(image) != subaru.FLASH_SIZE:
            raise ValueError(
                f"A Subaru image must be the full {subaru.FLASH_SIZE} bytes "
                f"(1 MB); this file is {len(image)} bytes.")
        on_state("write")
        flash = subaru.wait_for_powerup_flash if recover else subaru.flash_firmware
        res = flash(device, image, backup_path=out_backup_path,
                    write_boot=allow_boot,
                    pins=pins, on_status=on_status,
                    on_progress=on_progress, should_stop=should_stop)
        on_state("done")
        return res
    # Refuse an incomplete non-D2 flash BEFORE any car traffic -- it must not
    # erase (UDS) or unlock (VAG) an ECU it can't finish writing.
    if reason := flash_incomplete_reason(platform):
        raise ValueError(reason)
    if platform is not None and registry.protocol(platform) != "d2":
        from .protocols import security as _sec
        sec = security or {}
        # A UDS flash needs the ECU's loader (secondary bootloader) to complete.
        # P3 uses NoDiCE's bundled loader for the chosen engine (Denso or ME9),
        # so it needs no external file (the old tool's behaviour); a loader
        # picked in the UI still wins. Other UDS platforms bundle none.
        sbl_path = sbl_path or default_uds_loader(platform, ecu_addr, loader_variant)
        # Require a loader BEFORE any car traffic so the flash can't erase an
        # ECU it then can't program.
        if registry.protocol(platform) == "uds" and not sbl_path:
            raise ValueError(
                "No loader file is loaded, so NoDiCE won't start this flash.\n\n"
                "A UDS flash needs the ECU's loader (secondary bootloader) to do the actual "
                "erase and write. NoDiCE doesn't include one for this ECU -- load the loader "
                "file (a .vbf, e.g. the loader from VIDA or the ECU's software package) "
                "in the loader box on the Flash card, then try again.\n\n"
                "You'll also need the car's PIN entered, and for a first flash use a spare ECU "
                "-- this path has never been tested on a car.")
        key_fn = _sec.build_key_fn(registry.protocol(platform),
                                   pin=sec.get("pin"), sa2_program=sec.get("sa2"))
        on_state("write")
        res = _client_flash(device, platform, ecu_addr, firmware_path, base_address,
                            pins, on_status, on_progress, should_stop, key_fn=key_fn,
                            sbl_path=sbl_path)
        on_state("done")
        return res

    if problem := loader_problem(platform, ecu_addr, sbl_path):
        raise ValueError(problem)                       # before any car traffic
    sbl_path = resolve_sbl(ecu_addr, sbl_path, platform)
    sbl = load_firmware(sbl_path) if sbl_path else None
    me9, is_me7 = _is_me9_sbl(sbl), me7.is_loader(sbl)
    erase_at = d2.bootloader.ME9_ERASE_ALL if start is None else start
    if ecu_addr == tcu_aw55.TCM:
        chunks = _tcu_plan(firmware_path, base_address, start, sbl)
    elif me9:
        chunks = _me9_plan(firmware_path, base_address, start)  # checks before touching the car
    elif is_me7:
        chunks = me7.flash_chunks(firmware_path, base_address, start)
        if problem := me7.speed_problem(chunks, HS_BAUDRATE or registry.default_baud(platform)):
            raise ValueError(problem)
    else:
        chunks = _generic_plan(firmware_path, base_address, start)
    total = sum(len(d) for _, d in chunks)
    rec = _new_recorder("Flash")
    on_status = noting(rec, on_status)
    step = _Steps(on_status, 7 if out_backup_path else 6)

    try:
        with D2Connection(device, pins, with_ms=True, recorder=rec) as conn:
            can = conn.can
            _note_missing_buses(conn, on_status)
            try:
                on_state("fall_asleep")
                step("Putting the network to sleep")
                _sleep_buses(conn, on_status)

                on_state("start_pbl")
                step(f"Entering the bootloader of ECU 0x{ecu_addr:02X}")
                d2.bootloader.start_pbl(can, ecu_addr, on_status)

                on_state("load_sbl")
                if sbl is not None:
                    step(f"Uploading the secondary bootloader ({os.path.basename(sbl_path)})")
                    d2.bootloader.transfer_data(can, ecu_addr, sbl.chunks, None, on_status)
                    if sbl.call:
                        on_state("start_sbl")
                        on_status(f"Starting the secondary bootloader at 0x{sbl.call:X}...")
                        d2.bootloader.start_routine(can, ecu_addr, sbl.call, on_status)
                else:
                    step("No secondary bootloader for this ECU")

                if is_me7:                       # is this file for this ECU? Before anything is erased
                    if problem := me7.fit_problem(me7.look(can, ecu_addr, on_status), chunks):
                        raise ValueError(problem)

                if out_backup_path:
                    on_state("backup")
                    step("Backing up what's there now (slow)")
                    backup = bytearray()
                    for write_offset, data in chunks:
                        if sbl is not None:
                            backup += _sbl_read(can, ecu_addr, sbl, write_offset, len(data),
                                                on_progress, should_stop, on_status)
                        else:
                            backup += d2.bootloader.read_memory_checksum(
                                can, ecu_addr, write_offset, len(data), on_progress, should_stop)
                    with open(out_backup_path, "wb") as fh:
                        fh.write(bytes(backup))
                    on_status(f"Backup saved to {out_backup_path} ({len(backup)} bytes).")
                    if should_stop():
                        on_status("Stopped before erasing -- nothing was written.")
                        return {"written": False, "backup": out_backup_path}

                on_state("erase")
                step("Erasing")
                if me9:
                    d2.bootloader.erase_me9(can, ecu_addr, address=erase_at, on_status=on_status)
                elif is_me7:
                    me7.erase(can, ecu_addr, on_status)
                else:
                    d2.bootloader.erase_flash(can, ecu_addr, chunks)

                on_state("write")
                step(f"Writing 0x{total:X} bytes")
                from .progress_addr import track_address
                write_progress = track_address([(o, len(d)) for o, d in chunks], on_progress, on_address)
                if me9:
                    d2.bootloader.write_me9(can, ecu_addr, chunks, write_progress, on_status,
                                            pause_point=pause_point)
                elif is_me7:
                    me7.write(can, ecu_addr, chunks, write_progress, on_status, pause_point)
                else:
                    d2.bootloader.transfer_data(can, ecu_addr, chunks, write_progress, on_status)
                on_status("Written and verified.")
                on_state("done")
            finally:
                step("Waking the network")
                _wake_buses(conn, on_status)
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()
    return {"written": True, "backup": out_backup_path, "bytes": total}
