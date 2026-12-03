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

**Double-click `No-DiCE.bat`** in the No-DiCE folder. The window opens. No
typing, no commands.

Want a proper icon to launch from? Double-click **`Create Desktop Shortcut.bat`**
once — it puts a **No-DiCE** shortcut (with the custom icon) on your Desktop.
Launch from there afterwards. While the program runs, the same icon shows in
the Windows taskbar.

(If Windows hasn't found Python yet, the launcher tells you to install
Python 3.9+ with "Add Python to PATH" ticked, then try again.)

### The window

Three tabs across the top:

**Connection** — pick your adapter, choose the **CAN pins** (your MongoosePro
has two CAN channels; if a function finds nothing, switch this), and the **ECU**
(defaults to the engine ECM 0x7A). *Detect Adapter* confirms the adapter works;
*Identify ECU* asks the car for its VIN / configuration.

**Flasher** — five sub-tabs, matching your old tool:
- **Flash** — write a firmware `.bin`/`.vbf` (with an optional bootloader SBL).
  Before writing, it **automatically backs up** the regions it will overwrite
  and asks you to confirm.
- **Read** — dump ECU memory to a `.bin` (give a start address and size).
- **PIN** — PIN extraction. (See the honest note under *Status*.)
- **Wakeup** — send CAN wakeup frames.
- **Test** — a quick connectivity check.

**Logger** — load a parameters file (`.ecu`/`.csv`), then *Start Logging* to see
live values and save them to a CSV.

Reading, logging, identifying, waking and testing are all **safe** — they can't
harm an ECU. **Flash** is the only one that writes, and it backs up first and
asks before doing anything.

### (Optional) command-line fallback

The same adapter detection and a listen-only CAN sniffer also exist as scripts
(`python scripts\detect_adapter.py`, `python scripts\sniff_can.py`). You don't
need these — the window is the normal way in.

---

## How it's organised (plain overview)

```
No-DiCE.bat                 <- double-click to open the window
Create Desktop Shortcut.bat <- double-click once for a Desktop icon
app.py                      same as the .bat, for `python app.py`
assets/no-dice.ico          the program icon
nodice/
  ui/           the window you see (app.py)
  operations.py the actions behind every button (identify, log, read, flash...)
  j2534/        talks to the adapter's Windows driver (find/open/read/write CAN)
  can/          a simple CAN "frame" and a send/receive channel
  protocols/d2/ the ECU's language for P1: framing, requests, bootloader/flash
  platforms/    per-car settings -- p1.py is your car (Bosch ME9.0, D2 over CAN)
  formats/      VBF + .bin firmware loading
  logging_params.py  reads your logger parameter files and scales values
scripts/        optional command-line fallback
tests/          byte-level checks that run on any computer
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

Complete first version of the program, built in one pass from the old tool's
P1/D2 logic — ready to run and then debug on the car together.

What's wired up: Connection (detect/identify), Logger (register + live values +
CSV), Read/dump, Flash (with auto-backup + confirm), Wakeup, Test. The byte-level
pieces (D2 framing, VBF parsing, value scaling, request/response) are covered by
tests that pass.

Honest notes:
- None of the on-car protocol sequences have been run against a real car yet, so
  expect to debug them together — especially reading and flashing, which were
  broken in the old tool for P1. They're ported faithfully and marked UNVERIFIED
  in the code.
- **PIN extraction** is not functional: the original tool left D2 PIN cracking as
  a stub (D2 has no standard security-access command), so the button explains
  that rather than pretending. We'll build the real sequence from a capture of
  your ECM's auth exchange.
- The window itself was written and error-checked but couldn't be clicked in the
  build environment (no Windows there) — you're the first to actually open it.
