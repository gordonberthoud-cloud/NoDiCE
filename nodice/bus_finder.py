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

Round 2 (v0.5.7), after Gordon's first run: HS heard 962 frames, MS alone
heard nothing, "MS with HS open" heard 1 odd frame, and PHYSICAL_CHANNEL heard
12 frames with random-looking ids in listen-only mode. That pattern fits the
adapter NOT really switching to pins 3+11: a 125k receiver left on the 500k
engine pins hears nothing (normal mode) or the odd garbled frame (listen-only).
So round 2 adds:
  7. pins 3+11 at 500k: if it hears the SAME ids as the engine bus, the
     adapter ignored the pin switch (decisive)
  8. pins 11+3 (reversed order) at 125k
  9. ISO15765_PS on pins 3+11 at 125k (the pin-switched protocol JLR's own
     MS-CAN tools use), pass-all
and for every pin-switched way, reads the pin setting back (GET_CONFIG) and
shows the first frames' bytes, so real traffic and noise can be told apart.

Round 3 (v0.5.12): the 2026-12-08 Sleep test proved what we SEND on the body
bus reaches the car (the dash went dark), so the pins do switch for sending
and only listening fails. Round 3 adds LISTEN-ONLY ways (nothing is sent on
them, not even the wakeup):
 10. J2534-2 CAN_CH1 at 125k (the adapter's own second CAN channel, no pin
     setting), and the same with pins 3+11 set
 11. ISO15765_CH1 at 125k
 12. pins 3+11 at 125k with the bit timing left to the adapter AND both id
     kinds accepted, opened with the pins set before anything else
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


def _ps_at(proto, pins, baud, flags=c.CAN_29BIT_ID):
    def opener(lib):
        ch = lib.connect(proto, flags, baud)
        ch.set_config([(c.J1962_PINS, pins)])
        ch.set_config([(c.DATA_RATE, baud), (c.LOOPBACK, 0)])
        _pass_all(ch)
        return ch
    return opener


def _ch1(proto, pins=None):
    def opener(lib):
        ch = lib.connect(proto, CAN_ID_BOTH, p1.MS_BAUDRATE)
        if pins is not None:
            ch.set_config([(c.J1962_PINS, pins)])
        _pass_all(ch)
        return ch
    return opener


def _ms_bare_both(lib):
    ch = lib.connect(c.CAN_PS, CAN_ID_BOTH, p1.MS_BAUDRATE)
    ch.set_config([(c.J1962_PINS, p1.MS_PINS)])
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
        ("Pins 3+11 at 500k (does the pin switch happen at all?)",
         ms(_ps_at(c.CAN_PS, p1.MS_PINS, 500000)), "MS"),
        ("Pins 11+3 (reversed) at 125k", ms(_ps_at(c.CAN_PS, 0x0B03, p1.MS_BAUDRATE)), "MS"),
        ("ISO15765_PS on pins 3+11 at 125k", ms(_ps_at(c.ISO15765_PS, p1.MS_PINS, p1.MS_BAUDRATE)), "MS"),
        # Round 3: listen only (nothing sent).
        ("Second CAN channel (CAN_CH1) at 125k, listen only", ms(_ch1(c.CAN_CH1)), "MS", False),
        ("CAN_CH1 + pins 3+11 at 125k, listen only", ms(_ch1(c.CAN_CH1, p1.MS_PINS)), "MS", False),
        ("ISO15765_CH1 at 125k, listen only", ms(_ch1(c.ISO15765_CH1)), "MS", False),
        ("Pins 3+11 at 125k, adapter's own timing, both id kinds, listen only",
         ms(_ms_bare_both), "MS", False),
    ]


def find_body_bus(device, pins=p1.PINS_DEFAULT, on_status=None, recorder=None, listen_s=LISTEN_S):
    """Try each way of opening the body bus; returns [result dict] and reports
    one plain line per way through on_status."""
    on_status = on_status or (lambda m: None)
    results = []
    lib = j2534.shared.acquire(device.function_library)
    try:
        for name, opener, bus, *opt in _attempts(pins):
            send = opt[0] if opt else True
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
                if getattr(ch, "protocol_id", None) in (c.CAN_PS, c.ISO15765_PS, c.CAN_CH1, c.ISO15765_CH1):
                    try:
                        res["pins_readback"] = ch.get_config(c.J1962_PINS)
                    except Exception as exc:  # noqa: BLE001 - not every driver answers
                        res["pins_readback"] = f"unreadable ({exc})"
                can = J2534CanChannel(ch)
                can.clear_rx()
                before = _listen(can, listen_s, recorder, bus)
                if send:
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
                res["sample"] = [f"{f.can_id:08X}: " + " ".join(f"{b:02X}" for b in f.data)
                                 for f in frames[:3]]
            except Exception as exc:  # noqa: BLE001 - the error IS the answer
                res["error"] = str(exc)
            finally:
                for o in opened:
                    try:
                        o.disconnect()
                    except Exception:
                        pass
            hs = next((r for r in results if r["bus"] == "HS" and r.get("ids")), None)
            if bus == "MS" and hs and res.get("ids"):
                res["same_as_hs"] = len(set(res["ids"]) & set(hs["ids"]))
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
    rb = res.get("pins_readback")
    if rb is not None:
        extra += f" [adapter says pins = {rb:#06x}]" if isinstance(rb, int) else f" [pins {rb}]"
    if res.get("same_as_hs"):
        extra += f" [{res['same_as_hs']} of these ids are ENGINE-bus ids]"
    if res.get("sample"):
        extra += " first: " + " | ".join(res["sample"])
    if not n:
        return f"{name}: heard NOTHING{extra}"
    ids = res["ids"]
    shown = ", ".join(f"{i:08X}" for i in ids[:4]) + (" ..." if len(ids) > 4 else "")
    return f"{name}: heard {n} frames from {len(ids)} ids ({shown}){extra}"


# Fewer frames than this in ~3 s isn't a working 125k body bus (it chatters
# hundreds of frames a second with the key on); it's noise or one stray frame.
REAL_TRAFFIC = 30


def summary(results):
    hs = next((r for r in results if r["bus"] == "HS"), None)
    working = [r for r in results if r["bus"] == "MS" and r.get("frames", 0) >= REAL_TRAFFIC
               and not r.get("same_as_hs")]
    on_hs_pins = [r for r in results if r["bus"] == "MS" and r.get("same_as_hs")]
    if hs is not None and not hs.get("frames"):
        return ("RESULT: even the engine (HS) bus was silent. Is the key in position II "
                "and the adapter firmly in the OBD port?")
    if on_hs_pins and not working:
        return ("RESULT: a pins-3+11 channel heard ENGINE-bus traffic (\"" + on_hs_pins[0]["name"]
                + "\"), so this adapter is ignoring the pin switch and staying on the engine pins. "
                "Send me these lines.")
    if working:
        return ("RESULT: the body bus WORKS when opened as \"" + working[0]["name"]
                + "\". Send me these lines and I'll switch NoDiCE to that way.")
    return ("RESULT: no way of opening the body bus heard real traffic (at most a few stray frames), while the engine bus did. "
            "The adapter probably isn't reaching OBD pins 3 + 11 at 125k. Send me these lines.")


# ---------------------------------------------------------------------------
# Sleep test: does what we send on ONE bus reach the car?
#
# Gordon sees the dashboard go dark during every read/flash. But NoDiCE sends
# the sleep message (FF 86) on BOTH buses then, and the CEM -- which runs the
# body network -- sits on the engine (HS) bus, so the dash going dark doesn't
# show which bus did it. This sends the sleep on ONE bus only, for a few
# seconds, then wakes both. If the dash goes dark with "body bus only", our MS
# sending works (and only our MS listening is broken). Opened exactly the way
# read/flash open it (D2Connection with the MS bus).
# ---------------------------------------------------------------------------

SLEEP_TEST_S = 6.0


def sleep_test(device, pins=p1.PINS_DEFAULT, which="ms", on_status=None, recorder=None,
               seconds=SLEEP_TEST_S):
    from .operations import D2Connection          # local: operations imports this module
    from .protocols.d2 import bootloader
    on_status = on_status or (lambda m: None)
    with D2Connection(device, pins, with_ms=True, recorder=recorder) as conn:
        if which == "ms" and conn.ms is None:
            raise RuntimeError("Couldn't open the body (MS) bus: " + (conn.ms_error or "unknown reason"))
        target = conn.ms if which == "ms" else conn.can
        label = "BODY (MS) bus only" if which == "ms" else "ENGINE (HS) bus only"
        on_status(f"Sending 'go to sleep' on the {label} for {seconds:.0f} s. "
                  "Watch the dashboard now...")
        bootloader.fall_asleep([target], seconds=seconds)
        on_status("Waking both buses again...")
        bootloader.wake_up(conn.buses)
    on_status(f"Done. Did the dashboard go dark while the {label} was told to sleep? Tell me yes or no.")
