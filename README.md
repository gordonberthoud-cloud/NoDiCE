# NoDiCE

A UI-first tool for **logging and flashing Volvo ECUs** over a J2534 adapter.
Every feature is a button — there is no command line to drive.

NoDiCE is an independent, ground-up implementation. It references the older
VolvoTools CLI only for protocol details (message sequences, timings,
parameter definitions); none of its code is reused.

Built and proven on a **Volvo P1 / Bosch ME9.0** car. Other platforms exist in
the app but are **not tested on a real car** — see [Platforms](#platforms) and
[What's proven](#whats-proven).

---

## Install (Windows, no Python needed)

1. Open the **Releases** page on GitHub and download **`NoDiCE-Setup.exe`** from
   the newest release.
2. Run it. It installs into `Program Files\NoDiCE` and adds a Start Menu entry,
   an optional desktop shortcut, and an uninstall entry in *Settings → Apps*.

**To update:** click **Check for Updates** in the app (Settings page). It
downloads the newer installer, which replaces NoDiCE and restarts it. Your
logs, CSVs and presets are never touched.

The exe is **32-bit on purpose** — J2534 adapter drivers (including the
MongoosePro's) are 32-bit, and a 64-bit program can't load them.

> **Private-repo key:** while the GitHub project is private, the first
> **Check for Updates** asks you to paste a read-only GitHub token. The dialog
> walks you through making one and saves it only on your PC
> (`%APPDATA%\NoDiCE\github-key.txt`).

---

## Hardware

- **Wired (J2534):** any J2534 adapter. Developed with a **MongoosePro JLR**;
  a **Tactrix Openport** also reads and flashes P1 (high-speed bus only).
- **Wireless (WiCAN Pro, Bluetooth / Wi-Fi):** a Wired / Wireless switch on the
  Connection page. Every page and button works the same with either: read,
  flash and log, Identify, fault codes, the dash and buses, CAN bus, Haldex.
  The WiCAN flashes the P1 engine ECU by itself, so that goes on if the
  connection drops. **Never run on a real WiCAN or ECU:** see
  `firmware/wican/README.md` for the order to test it in.
- **Other OBD2 adapters (ELM327 type: Veepeak, vLinker, OBDLink ...):**
  Bluetooth ones are in the same Wireless list, USB ones in the Wired list.
  They differ a lot, so **Test connection** first measures yours on the car, only
  asking the engine ECU for data. NoDiCE then allows what it passed: logging and
  fault codes, reading too, or flashing too. One that loses even one of 1,000
  messages can't flash with Volvo's loader. The test also says how long a flash
  should take: a slow adapter gets a strong warning, and you decide. Reading and
  flashing are measured for each kind of car. Boot area writes need a cable, or
  an adapter that finishes the flash by itself. Most only reach the engine bus.
  What your adapter can't do is grey, and pointing at it says why.
  An OBDLink EX or MX+ or a vLinker FS also reaches the dash and the other body
  modules, once the dash answered in the test. **Never run on a real one.**

**[Full list of supported adapters](nodice/data/supported_adapters.csv)**: the kinds,
the ones added by name, and the ones tested on a car. In the app: *Connection →
Supported adapters*.

## Platforms

Pick the car on the Connection page (grouped by maker). The feature set shown
follows the platform.

- **Volvo P1 (D2 over CAN)** — the proven platform: read, flash, logger, DTCs.
- **Volvo P2 and P80 (Bosch ME7 petrol engine ECU)** — read, flash, checksums and
  logger, with their own loader. P2 comes in two network speeds: 250k up to about
  mid 2004 and 500k after that. **Identify car** finds out which by listening.
  250k cars (and P80) also need an adapter with a K-line (ISO 9141), so not a wireless one.
  **Check K-line** (Connection page, Advanced) asks the adapter; every job on these cars checks it first.
  Worked out from the ECU's code and tried on a pretend one, **never on a real car**.
- **Volvo P1 UDS / P2 UDS / P3 / SPA**, **Ford KWP / UDS / S197 Mustang**,
  **VAG TP2.0 (EDC17 + MED9)**, **Haval UDS** — present and gated to their own
  features, but **never tested on a real car**.

---

## Features

**Connection** — the adapter (wired or wireless) and the car: platform and target ECU.
CAN pins, baud rate and the adapter timing test are under Advanced.
**Detect adapter** and **Test connection** check the link; **Identify car** reads the VIN, model,
engine, ECU part numbers and platform (read-only, with optional
auto-select-platform). It first listens for the network speed. An older P2 or
a P80 may only be found with P2 (250k) or P80 picked as the platform.

**Flasher** — Read and Flash side by side:
- **Read (backup):** whole flash (2 MB), maps only, or a custom range. Safe.
- **Flash:** pick a 2 MB `.bin`; a P1 ME9.0 file with wrong checksums is
  corrected on the way to the car (your file is never changed), and a file that
  can't be corrected is refused. Start address `0x020000` (whole program) or
  `0x1E0000` (that 64 KB block). Writes, respects the bootloader's busy signal,
  verifies by checksum, and always wakes the buses afterward. The loading bar
  shows the address being written as it goes.
- **Loaders:** the stock Volvo bootloader, or NoDiCE's own **fast loader**
  (reads all 2 MB, then rewrites only the blocks that differ). Proven
  on a real ME9 over a MongoosePro: fast read, Compare, and a fast flash of
  changed blocks (3 blocks, 23 seconds). Not proven yet: a full rewrite, boot
  area writes, recovery from an interrupted flash, and wireless flashing.
- **If a flash is cut short:** the ECU waits in its bootloader. Keep the power on
  and flash again. **Wait for power-up** is for an ECU that was flashed but
  crashes: it catches the bootloader in the moment before the software starts
  (new, not tried on a real ECU yet).
- **Advanced → Checksums:** see which blocks of a 2 MB P1 ME9.0 `.bin` are wrong
  and save a corrected copy. File only; nothing is sent to the car.

**Logger** — the full logger: a parameters table (every column), live values
with rolling min/max, CSV recording (Start/Stop/Save), a search bar, and up to
4 scrolling **Graphs** with Y1/Y2 axes. **Add from A2L…** imports labels from a
built-in A2L (Ford Focus RS ME9.0C, 13,101 labels) and finds each one in your
own `.bin` by matching the surrounding code, with a confidence column. Your setup
(parameters, plots and axes) saves as a `.nodice` preset; load one and it looks
every label up again. Always confirm found values on the car.

**Haldex (AWD)**, P1 only and **never tested on a car** — *Add → Haldex channels* in
the Logger logs what the AWD module broadcasts, by listening only (wired adapter,
not mixed with other parameters). *DTCs → More reads* asks it for live data and
any module for its software numbers. *Read memory (bootloader)*
there tries a 64-byte read through the Haldex's bootloader. It can't write or erase,
but its commands come from an S60R's Haldex, so try it on a spare one first.

**Transmission (TCU)**, P1 five-cylinder petrol automatics (Aisin AW55-50/51) and
**never tested on any TCU** — pick *TCM 0x6E* as the target ECU on the Connection
page and the Flasher reads its 512 KB while it runs, or flashes `0x8000`-`0x7FFFF`
(never the boot area). Its checksum is handled like the Saab version of the same
TCU, which nobody has confirmed for Volvo, so NoDiCE asks before correcting it.
An ELM327-type adapter can flash it too if it passed its own test.
*Add → Transmission (TCU) channels* in the Logger shows gear, selector, fluid
temperature, ratio, torque and solenoids. Its fault codes are on the DTCs page.
Try it on a spare TCU first.

**DTCs** — **Read codes** (OBD-II stored/pending/permanent with plain-English
text, freeze frame, emissions readiness, plus Volvo's own D2 codes with every meaning
a public list gives them, not confirmed per car; on a P1, the engine's Volvo codes
show the P-code the ECU itself pairs them with)
and **Clear codes**. Ignition on, engine off.

**Dash and buses** — set the clock to PC time, wake the buses, find and listen to
the body bus.

**CAN bus** — watch every frame (running list or one row per ID with count and
period), filter, pause, save to CSV, and build and send frames.

**Convert** — a unit converter and a calculator, for working with log values.

**PIN** — a Volvo UDS seed/key PIN brute-forcer. Shown **only** on the Volvo UDS
platforms (P1 UDS / P2 UDS / P3 / SPA); hidden on P1/D2 and everything else,
which don't use that login. **Never tested on a real UDS car.**

**Settings** — light/dark mode (**System** by default — follows Windows and
switches with it — or Light / Dark), Check for Updates, the error log viewer,
and CAN traffic logs. Your adapter, pins and ECU are remembered between sessions.

---

## Safety

- Reading, logging, identifying, waking, testing, the checksum check and the Convert page
  are **read-only / listen-only** on the car side — they can't harm an ECU.
- **Flash** is the only action that writes. It checks the file, asks before
  doing anything, and never writes a P1 ME9.0 file whose checksums it can't put right. If a
  flash stops part-way the boot area is untouched, so you can simply try again.
- The battery voltage the adapter sees is shown at the bottom of the sidebar;
  starting a read/flash below 11.2 V prompts you to connect a charger, and a
  mid-job drop lets you Pause between blocks and Resume.

## What's proven

On Gordon's P1 / ME9.0 car: adapter detection, Read VIN, Identify, live logging,
Wakeup, in-app updates, and a **full 2 MB ECU read** (stock and fast loader,
and over Tactrix) byte-identical to the file. A **full stock-loader flash** over
Tactrix wrote and verified, and the car ran.

Still unproven: fast-loader **write**, everything over wireless, the PIN
cracker, and every non-P1 platform. These are marked in the app and in this
README; confirm them on a spare ECU or bench before trusting them.

---

## Running from source (optional)

Install **Python 3.9+** (tick *Add Python to PATH*) and your adapter's driver,
then double-click **`NoDiCE.bat`**. The first run installs the UI and plotting
packages automatically. `Create Desktop Shortcut.bat` makes a desktop icon.

## Layout

```
NoDiCE.bat          double-click to open the window
nodice/
  ui/               the window (app.py, pages, theme, plots)
  operations.py     the action behind every button
  j2534/ can/       adapter driver + CAN frames/channel
  protocols/        per-car ECU languages (d2, uds, ...)
  platforms/        per-car settings (p1.py is the proven one)
  fastloader* wican* NoDiCE's own fast loader and WiCAN support
  elm_*             ELM327-type adapters, and the test of what they can do
  ui/limits.py      greys the buttons the picked adapter can't do
  formats/ logging_params.py  firmware loading + parameter scaling
tests/              byte-level checks that run on any computer
```

Each layer is small and independent. See `docs/ARCHITECTURE.md` for more.
