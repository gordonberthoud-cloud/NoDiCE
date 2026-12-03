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

## Running it

Open **Command Prompt**, go to the No-DiCE folder, and run the commands below.
(To get to the folder, type `cd ` then drag the No-DiCE folder onto the window
and press Enter.)

### Step 1 — check your adapter is visible (safe, nothing sent)

```
python scripts\detect_adapter.py
```

This lists your installed J2534 adapters and opens one to confirm No-DiCE can
talk to it. It does not touch any car. You should see your MongoosePro listed.

### Step 2 — listen to your car (safe, receive-only)

With the car's ignition on and the adapter plugged into the OBD port:

```
python scripts\sniff_can.py --seconds 30 --save mycar.csv
```

This **only listens** — it never sends anything to the car, so it cannot change
or harm anything. It prints every CAN message it hears and saves them to
`mycar.csv`. That recording is exactly what we'll use to get reading working
correctly for your P1.

If you see **no** messages, that's useful too: it most likely means your ECU is
on the adapter's *other* CAN channel (your adapter has two). Note it and we'll
adjust the bus selection.

---

## How it's organised (plain overview)

```
nodice/
  j2534/      talks to the adapter's Windows driver (find it, open it, read/write CAN)
  can/        a simple CAN "frame" and a send/receive channel
  protocols/  the ECU's language -- D2 today (what your P1 uses); UDS/KWP later
  platforms/  per-car settings -- p1.py is your car (Bosch ME9.0, D2 over CAN)
scripts/      the things you actually run (detect_adapter, sniff_can)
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

Early foundation. Working now: adapter detection and passive CAN sniffing.
In progress: faithfully porting the old tool's P1/D2 connect-and-read sequence
so we have something concrete to run and debug against the car.
