"""'Find body bus' test: why does the MS (125k body) bus hear nothing?

On Gordon's P1 + MongoosePro JLR, Set clock (v0.5.5) heard not one frame on
the MS bus with the key on, where body modules normally chatter non-stop. So
the dashboard never heard us either. This tries each plausible way to open the
125k body bus, one at a time, listens (before and after a wakeup), and says
which way, if any, hears traffic. Read-only apart from the harmless wakeup
(FF C8) that every read/flash already sends.

Ways tried (each opened fresh, then closed):
  1. HS bus as usual (sanity: the adapter hears the car at all)
  2. MS alone, exactly as NoDiCE opens it (CAN_PS, pins 3+11, 125k, sample 68)
  3. MS alone, pins + speed only (no sample point / loopback settings)
  4. MS alone, accepting 11-bit AND 29-bit ids
  5. MS while HS is also open (how Set clock / read / flash open it)
  6. Plain CAN at 125k with the PHYSICAL_CHANNEL flag (the old tool's first try)
"""

import time

from . import j2534
from .can.channel import J2534CanChannel
from .can.frame import CanFrame
from .j2534 import constants as c
from .platforms import p1

LISTEN_S = 1.5
CAN_ID_BOTH = 0x00000800          # J2534: receive both 11-bit and 29-bit ids
WAKE = CanFrame(0x000FFFFE, bytes([0xFF, 0xC8, 0, 0, 0, 0, 0, 0]), extended=True)


def _listen(ch, seconds, rec=None, bus="MS"):
    frames = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for f in ch.receive(max_frames=64, timeout_ms=100):
            frames.append(f)
            if rec is not None:
                rec.frame("RX", bus, f)
    return frames


def _pass_all(channel):
    channel.start_pass_filter([0, 0, 0, 0], [0, 0, 0, 0])


def _ms_standard(lib):
    ch = lib.connect(c.CAN_PS, c.CAN_29BIT_ID, p1.MS_BAUDRATE)
    ch.set_config([(c.J1962_PINS, p1.MS_PINS)])
    ch.set_config([(c.DATA_RATE, p1.MS_BAUDRATE), (c.LOOPBACK, 0),
                   (c.BIT_SAMPLE_POINT, p1.MS_BIT_SAMPLE_POINT)])
    _pass_all(ch)
    return ch


def _ms_minimal(lib):
    ch = lib.connect(c.CAN_PS, c.CAN_29BIT_ID, p1.MS_BAUDRATE)
    ch.set_config([(c.J1962_PINS, p1.MS_PINS)])
    _pass_all(ch)
    return ch


def _ms_both_ids(lib):
    ch = lib.connect(c.CAN_PS, CAN_ID_BOTH, p1.MS_BAUDRATE)
    ch.set_config([(c.J1962_PINS, p1.MS_PINS)])
    ch.set_config([(c.DATA_RATE, p1.MS_BAUDRATE), (c.LOOPBACK, 0)])
    _pass_all(ch)
    return ch


def _ms_physical(lib):
    ch = lib.connect(c.CAN, c.CAN_29BIT_ID | c.PHYSICAL_CHANNEL, p1.MS_BAUDRATE)
    _pass_all(ch)
    return ch


def _attempts(pins):
    """(name, opener) where opener(lib) -> (listen_channel, [channels to close])."""
    def hs(lib):
        ch, _ = p1.open_d2_channel(lib, pass_all=True, pins=pins)
        return ch, [ch]

    def ms(fn):
        def opener(lib):
            ch = fn(lib)
            return ch, [ch]
        return opener

    def ms_with_hs(lib):
        hs_ch, _ = p1.open_d2_channel(lib, pins=pins)
        try:
            ms_ch, _ = p1.open_ms_channel(lib, pass_all=True)
        except Exception:
            hs_ch.disconnect()
            raise
        return ms_ch, [ms_ch, hs_ch]

    return [
        ("HS bus (engine, 500k) - sanity check", hs, "HS"),
        ("MS alone, NoDiCE's normal settings", ms(_ms_standard), "MS"),
        ("MS alone, pins + speed only", ms(_ms_minimal), "MS"),
        ("MS alone, 11-bit and 29-bit ids", ms(_ms_both_ids), "MS"),
        ("MS while HS is open (Set clock's way)", ms_with_hs, "MS"),
        ("Plain CAN 125k + PHYSICAL_CHANNEL (old tool's 1st try)", ms(_ms_physical), "MS"),
    ]


def find_body_bus(device, pins=p1.PINS_DEFAULT, on_status=None, recorder=None, listen_s=LISTEN_S):
    """Try each way of opening the body bus; returns [result dict] and reports
    one plain line per way through on_status."""
    on_status = on_status or (lambda m: None)
    results = []
    lib = j2534.shared.acquire(device.function_library)
    try:
        for name, opener, bus in _attempts(pins):
            res = {"name": name, "bus": bus}
            if bus == "MS" and not p1.ms_bus_possible(pins):
                res["error"] = "skipped: CAN pins are set to 3 + 11 (the MS pins)"
                results.append(res)
                on_status(f"{name}: {res['error']}")
                continue
            on_status(f"Trying: {name}...")
            if recorder is not None:
                recorder.note(f"=== {name} ===")
            opened = []
            try:
                ch, opened = opener(lib)
                can = J2534CanChannel(ch)
                can.clear_rx()
                before = _listen(can, listen_s, recorder, bus)
                try:
                    can.send(WAKE)
                    if recorder is not None:
                        recorder.frame("TX", bus, WAKE)
                except Exception as exc:  # noqa: BLE001 - report, keep listening
                    res["send_error"] = str(exc)
                after = _listen(can, listen_s, recorder, bus)
                frames = before + after
                res["frames"] = len(frames)
                res["ids"] = sorted({f.can_id for f in frames})
                res["dim"] = any(len(f.data) > 1 and f.data[1] == 0x51 for f in frames)
            except Exception as exc:  # noqa: BLE001 - the error IS the answer
                res["error"] = str(exc)
            finally:
                for o in opened:
                    try:
                        o.disconnect()
                    except Exception:
                        pass
            results.append(res)
            on_status(describe(res))
            if recorder is not None:
                recorder.note(describe(res))
    finally:
        j2534.shared.release(lib)
    on_status(summary(results))
    return results


def describe(res):
    name = res["name"]
    if "error" in res:
        return f"{name}: couldn't open ({res['error']})"
    n = res.get("frames", 0)
    extra = f" (sending failed: {res['send_error']})" if res.get("send_error") else ""
    if not n:
        return f"{name}: heard NOTHING{extra}"
    ids = res["ids"]
    shown = ", ".join(f"{i:08X}" for i in ids[:4]) + (" ..." if len(ids) > 4 else "")
    return f"{name}: heard {n} frames from {len(ids)} ids ({shown}){extra}"


def summary(results):
    hs = next((r for r in results if r["bus"] == "HS"), None)
    working = [r for r in results if r["bus"] == "MS" and r.get("frames")]
    if hs is not None and not hs.get("frames"):
        return ("RESULT: even the engine (HS) bus was silent. Is the key in position II "
                "and the adapter firmly in the OBD port?")
    if working:
        return ("RESULT: the body bus WORKS when opened as \"" + working[0]["name"]
                + "\". Send me these lines and I'll switch NoDiCE to that way.")
    return ("RESULT: no way of opening the body bus heard anything, while the engine bus did. "
            "The adapter probably isn't reaching OBD pins 3 + 11 at 125k. Send me these lines.")
