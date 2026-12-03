# No-DiCE

A ground-up tool for **logging and flashing Volvo ECUs**, built UI-first in
Python. It talks to your J2534 adapter directly — it is not a wrapper around a
separate command-line program.

This is an independent implementation. It references the older VolvoTools CLI
only to get the protocol details (message sequences, timings, parameter
definitions) right. None of its code is reused here.

---

## What you need (one-time, on your Windows laptop)

1. **Windows 10/11** (the adapter driver is Windows-only).
2. **Python 3.9 or newer** — get it from <https://www.python.org/downloads/>.
   On the installer's first screen, tick **"Add Python to PATH"**.
3. Your **J2534 adapter's driver software** installed (you already have this —
   it's what the old tool used too).

There is **nothing to build and nothing to download each time**. You get the
code once, and every change just runs. To update later, download the newest
copy (or `git pull` if you use git) and run again.

---

## Opening No-DiCE (the window)

**Double-click `No-DiCE.bat`** in the No-DiCE folder. That's it — the window
opens. No typing, no commands.

(If Windows hasn't found Python yet, the launcher will tell you to install
Python 3.9+ with "Add Python to PATH" ticked, then try again.)

### Using the window

Everything is buttons, and everything here is **safe** — No-DiCE only listens
to the car, it never sends anything to the ECU.

1. **Detect Adapter** — pick your adapter in the dropdown (your MongoosePro
   should be there) and click *Detect Adapter*. It confirms No-DiCE can talk to
   it. Nothing is sent to any car.
2. **Start Listening** — with the ignition on and the adapter plugged into the
   OBD port, set how many seconds (or tick *Keep listening until I click Stop*)
   and click *Start Listening*. Every CAN message the car is sending scrolls in
   the Output box.
3. **Save capture to CSV** — saves what you heard to a file. **Send me that
   file** and I'll use it to get reading working correctly for your P1.

If you see **no** messages, that's useful too: it most likely means your ECU is
on the adapter's *other* CAN channel (your adapter has two). Tell me and I'll
switch which channel we open.

### (Optional) command-line fallback

If you ever want to run things without the window, the same two actions exist
as scripts: `python scripts\detect_adapter.py` and
`python scripts\sniff_can.py --seconds 30 --save mycar.csv`. You don't need
these — the window is the normal way.

---

## How it's organised (plain overview)

```
No-DiCE.bat   <- double-click this to open the window
app.py        same thing, for `python app.py`
nodice/
  ui/         the window you see (app.py)
  operations.py the actions behind the buttons (detect, capture) -- shared code
  j2534/      talks to the adapter's Windows driver (find it, open it, read/write CAN)
  can/        a simple CAN "frame" and a send/receive channel
  protocols/  the ECU's language -- D2 today (what your P1 uses); UDS/KWP later
  platforms/  per-car settings -- p1.py is your car (Bosch ME9.0, D2 over CAN)
scripts/      optional command-line fallback (same actions as the window)
```

Each layer is small and independent, so it's easy to change one piece without
breaking the others. See `docs/ARCHITECTURE.md` for more.

---

## Safety

- Everything shipped so far is **read-only / listen-only** on the car side. You
  cannot damage an ECU by listening to it or by reading from it.
- Anything that *writes* to the ECU (flashing) will come much later, only after
  reading is rock-solid, and will require a full backup first.
- This is verified only on a **P1 / Bosch ME9.0** car. Other platforms are not
  supported yet and are not assumed to work.

## Status

Early foundation with a working window. Working now: a desktop app that detects
your adapter and captures live CAN traffic (listen-only). Under the hood, the
old tool's P1/D2 message format is ported and tested, ready to debug against
your car using the captures you save.
