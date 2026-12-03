# Architecture

No-DiCE is built in clean layers, lowest (hardware) to highest (UI). Each layer
only knows about the one directly below it, so any layer can be changed or
tested on its own.

```
        UI  (added later -- customtkinter or PySide6)
         |   calls operations directly, in-process (no CLI, no text parsing)
         v
   operations   flash / read / log / pin        (built incrementally)
         |
         v
   protocols/   D2 today;  UDS, KWP, TP20 later
         |          - D2 = the language P1/P2/P80 Volvos speak
         v
   can/         CanFrame + CanChannel (abstract send/receive)
         |          - lets us swap transports later without touching protocols
         v
   j2534/       the physical adapter via its Windows driver (.dll)
```

## Layer notes

### `nodice/j2534/`
A faithful, thin wrapper over the J2534 v04.04 API using Python's built-in
`ctypes`. No Volvo logic here.
- `registry.py` — finds installed adapters in the Windows registry
  (`PassThruSupport.04.04`) and gives us each driver's `.dll` path.
- `structs.py` — the C structures (`PASSTHRU_MSG`, `SCONFIG`) laid out exactly
  as the driver expects.
- `api.py` — `J2534Library` (load driver, open adapter) and `J2534Channel`
  (connect, filter, read, write). The CAN id ↔ message byte mapping matches the
  old tool's `J2534ChannelAdapter.cpp`.
- `constants.py` — the fixed numbers from the J2534 spec.

### `nodice/can/`
- `frame.py` — a `CanFrame` (id + up to 8 data bytes + extended flag).
- `channel.py` — `CanChannel` (abstract) and `J2534CanChannel` (sends frames
  through a J2534 channel). Protocols only ever see `CanChannel`.

### `nodice/protocols/d2/`
The D2 protocol, ported from the old tool so behaviour matches and we can
debug against the car.
- `framing.py` — builds a D2 request into CAN frames (`encode_request`, a port
  of `generateCanFrames`) and reassembles responses (`decode_response`). The
  response reassembler is **UNVERIFIED** until confirmed against real captures.
- `messages.py` — the request catalog (VIN, vehicle config, enable
  communication, read-by-address, logging register/unregister), ported from
  `D2Messages.cpp`. Only read-only requests are included; write/erase/boot
  requests are intentionally left for the later, guarded flashing work.

### `nodice/platforms/`
- `p1.py` — Gordon's car: D2 over 29-bit CAN at 500 kbit/s, engine ECU at
  address `0x7A`. `open_d2_channel()` ports the old `openChannel()` setup.
  Other platforms are deliberately absent until they can be tested.

## Why port the old tool instead of designing fresh?

Gordon's call: faithfully reproduce what the old CLI *tried* to do for P1
first, then debug on-car once we can see what it attempts and where it fails.
So the D2 port mirrors the old sequences closely, and anything we can't yet
confirm on a real car is marked UNVERIFIED rather than quietly trusted.

## Testing without a car

The protocol/framing layers are plain Python and can be unit-tested on any OS
(see `tests/`). Only the `j2534` driver calls need Windows + the adapter.
