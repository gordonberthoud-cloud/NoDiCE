# NoDiCE

A ground-up tool for **logging and flashing Volvo ECUs**, built UI-first in
Python. It talks to your J2534 adapter directly — it is not a wrapper around a
separate command-line program.

This is an independent implementation. It references the older VolvoTools CLI
only to get the protocol details (message sequences, timings, parameter
definitions) right. None of its code is reused here.

---

## Easiest: install NoDiCE (no Python needed)

1. Open the project's **Releases** page on GitHub and download
   **`NoDiCE-Setup.exe`** from the newest release.
2. Double-click it. Windows asks for permission (it installs into
   `Program Files\NoDiCE`), then you get a **Start Menu** entry, an optional
   **desktop shortcut**, and a normal uninstall entry in
   *Settings → Apps*.

To update, click **Check for Updates** in the app. It downloads the newer
`NoDiCE-Setup.exe`, Windows asks for permission once, and the installer
replaces NoDiCE and starts it again. Your logs, CSVs and `.ecu` files are never
touched.

The installed copy is a "one-folder" build, so it opens quickly. Each release
has only the installer, `NoDiCE-Setup.exe`.

> **Private repo, one-time key:** because the GitHub project is private, the
> first time you click **Check for Updates** NoDiCE asks you to paste a GitHub
> key. The dialog walks you through it and has a button that opens the right
> GitHub page:
> 1. **Token name:** `NoDiCE updates`. **Expiration:** the longest option.
> 2. **Repository access:** *Only select repositories* → **NoDiCE**.
> 3. **Permissions:** **Contents** → **Read-only**.
> 4. **Generate token**, copy it (starts with `github_pat_`), paste it into
>    NoDiCE, and click **Save**.
>
> The key is read-only, limited to NoDiCE, and saved only on your PC
> (`%APPDATA%\NoDiCE\github-key.txt`). If the project is ever made public, no
> key is needed.

The exe is **32-bit on purpose**: J2534 adapter drivers (including the
MongoosePro's) are 32-bit, and a 64-bit program can't load them. It's built
automatically on a Windows machine by GitHub Actions
(`.github/workflows/build-exe.yml`). **Releasing is automatic:** when a change
is merged into `main` with a new version number in `nodice/__init__.py`, the
workflow builds once and publishes Release `vX.Y.Z` with `NoDiCE-Setup.exe`
attached, a few minutes later. Then **Check for Updates** finds it.
Merging without a version bump builds but publishes nothing. (`NoDiCE.iss` is
the Inno Setup installer script.)

If something goes wrong, the error appears in the **Output** box of the tab you
were on, and a copy (with technical detail) is saved to
`%LOCALAPPDATA%\NoDiCE\logs\NoDiCE-errors.log`. Open **Settings** (bottom of
the sidebar) > **View Error Log** to read, copy or clear it, or open its folder.
Settings also has **Check for Updates**. Your adapter, CAN pins and target ECU
are remembered between sessions (`%APPDATA%\NoDiCE\settings.json`), and every
Browse / Save window opens in the last folder you used, and the
Connection lists can be sorted A-Z or by most used.

## Logger, like v1.5.0

- **Connect** shows live values and keeps min/max in memory only. Nothing is
  written to disk.
- **Start Logging** (connects first if needed) records to a
  temporary `tempLog_NNN.csv` (kept in `%LOCALAPPDATA%\NoDiCE\temp-logs`).
  **Stop** pauses; Start again adds another session.
- **Save Log** joins all sessions into one `Datalog_NNN.csv` (you pick the
  name) and removes the temp files.
- Parameters can't be changed while recording.
- The log file always records every parameter ticked On. The **search bar**
  (name, description or unit) and the plot choices only change what's on screen;
  the search filters the Parameters list and the Graphs lists together.
- **Graphs** (was Live Plot): click a name to cycle off → Y1 → Y2 (every plot has a
  right-hand Y2 axis). **Hide unselected** shows only plotted names.
  Double-click the left or right axis to type a min/max (Auto / OK / Cancel).
- The screen refreshes about 7 times a second, and only the tab you're on, so
  scrolling and switching tabs stay smooth while connected.

## Identify

**Identify** asks the central module (CEM, address 0x50) for the VIN (D2
request `B9 FB`) and the vehicle configuration (`B9 FC`), and the engine ECU
(0x7A) for its identification (`B9 F0`, part numbers). From the VIN it shows
make, model, model year and engine (public Volvo VIN tables; a best guess),
and the platform. With **Auto-select platform** ticked, it sets the Car
Platform for you. The vehicle configuration is a coded list of the car's
options that NoDiCE shows raw (not decoded yet). Nothing is written to the car.

---

## Running from source (alternative)

## What you need (one-time, on your Windows laptop)

1. **Windows 10/11** (the adapter driver is Windows-only).
2. **Python 3.9 or newer** — get it from <https://www.python.org/downloads/>.
   On the installer's first screen, tick **"Add Python to PATH"**.
3. Your **J2534 adapter's driver software** installed (you already have this —
   it's what the old tool used too).

There is **nothing to build and nothing to download each time**. You get the
code once (clone it with GitHub Desktop), and every change just runs.

**To update later, you never have to touch GitHub Desktop again** — just open
NoDiCE and click **Check for Updates** on the Settings page. It pulls the newest
version from GitHub, installs it, and restarts into the new version. Your saved
logs, CSVs and parameter files are left untouched. (See *Keeping NoDiCE up to
date* below.)

The first time you run it, the launcher also installs the two packages the new
styled window needs (customtkinter + matplotlib) automatically — so it's still
effectively one double-click.

---

## Opening NoDiCE (the window)

**Double-click `NoDiCE.bat`** in the NoDiCE folder. The window opens. No
typing, no commands.

Want a proper icon to launch from? Double-click **`Create Desktop Shortcut.bat`**
once — it puts a **NoDiCE** shortcut (with the custom icon) on your Desktop.
Launch from there afterwards. While the program runs, the same icon shows in
the Windows taskbar.

(If Windows hasn't found Python yet, the launcher tells you to install
Python 3.9+ with "Add Python to PATH" ticked, then try again.)

### The window

Three tabs across the top:

**Connection** — pick your adapter, choose the **CAN pins** (your MongoosePro
has two CAN channels; if a function finds nothing, switch this), and the **ECU**
(defaults to the engine ECM 0x7A). *Detect Adapter* confirms the adapter works;
*Identify* shows the VIN, model, engine, engine ECU part numbers and platform (read-only).

**Flasher** — one page, Read and Flash side by side:
- **Read (backup)** — pick an area: *Whole flash* (both areas the bootloader can
  read, saved as a 2 MB file with `0xFF` in the boot area `0x0`-`0x1FFFF` and
  the blocked `0x90000`-`0x9FFFF`), *Maps only* (`0x1C2000`-`0x1DFFFF`) or
  *Custom* (start + size). NoDiCE uploads its built-in P1 ME9.0 bootloader
  (part 30641755 at `0x7F81D0`) and reads one byte at a time with its checksum
  command. Both buses are always woken afterwards.
- **Flash** — pick a full 2 MB `.bin`; its checksums are shown as soon as you
  pick it. Clicking Flash first shows a reminder to have a recovery method and
  a backup read (**Go to Read** or **Acknowledge and Proceed**; *Don't show
  again* hides it, Settings turns it back on). A P1 ME9.0 `.bin` with wrong
  checksums is refused. **Start:** `0x020000` (whole program area) or
  `0x1E0000` (only the 64 KB block `0x1E0000`-`0x1EFFFF`), the only two the
  stock bootloader accepts; **Custom** shows a box for any address (the stock
  bootloader refuses others with F9 02, and NoDiCE stops with nothing erased).
  NoDiCE waits for the erase, writes while respecting the bootloader's "busy"
  signal, checks every 64 KB by checksum, and always wakes the buses afterwards.
- **Wake buses**, **Test connection** and **Stop** sit under the two cards.
  **Advanced** holds your own SBL and the base address (leave them empty / 0x0
  for the engine ECU). PIN extraction isn't available on P1: the old tool's D2
  PIN step never sent anything, and no PIN is needed to read, log or flash the
  engine ECU.

**Checksum** — open a full 2 MB P1 ME9.0 `.bin`, check both checksum tables
(the code table at `0x0A0000` and the calibration table inside the maps, found
by its shape), and save a corrected copy under a new name. It refuses to save
if anything other than the checksum fields would change, or if it can't find
both tables. File only: nothing is sent to the car. (Method: 16-byte big-endian
entries `start, end (inclusive), sum, ~sum`; sum = 32-bit total of 16-bit
big-endian words. Calibration-table addresses are file offset + `0x400000`.)

**Logger** — the full logger from your v1.5.0 UI:
- A **Parameters** table with every column (On/Name/Live/Min-Max/Unit/Address/
  Size/Bitmask/Signed/Inverse/Factor/Offset/Comment). Click the **On** cell to
  toggle a row, double-click a row to edit it, or use **Add / Edit / Remove /
  Enable All / Disable All**, and **Load / Save / Save As / Clear All**.
- **Connect ECU** to start live values and rolling **Min/Max** (with **Reset
  Min/Max**).
- A **Graphs** tab with up to 4 scrolling plots, a selectable time window,
  per-parameter Y1/Y2 axis assignment, and Pause.
- **Add from A2L…** — NoDiCE has a built-in A2L (Ford Focus RS ME9.0C
  P050F100, 13,101 RAM labels). Search by name or description and add labels
  with size, sign, factor, offset, unit and bitmask filled in. Load **your own
  .bin** and NoDiCE finds each label in it by matching the code that uses it,
  against its built-in Ford and Volvo P010BC00 masters, with a confidence
  (Match column). Labels you've **proven on your car** are used as given and
  help find the rest. The first search of a new .bin takes about 30 s and is
  then remembered. You can also load another A2L plus the binary it belongs
  to. Labels you type in yourself show "manual" and are never touched.
  Check found values on the car.
- **Loading a .ecu** looks every label up by name in the A2L and finds it in
  your .bin (the A2L address and Match columns fill in). Labels you typed in
  yourself ("manual" or "edited") and labels the A2L doesn't have keep their
  address. **Match to A2L…** does the same again on demand, and asks before
  replacing an address that differs.
- **Connect**, **Start / Stop Logging** and **Save Log…** side by side at the bottom, and a
  **Messages** strip (closed until something goes wrong) above them, to
  record a timestamped CSV.

Reading, logging, identifying, waking and testing are all **safe** — they can't
harm an ECU. **Flash** is the only one that writes; it checks the file and asks
before doing anything, and refuses a P1 ME9.0 file whose checksums are wrong.

### Keeping NoDiCE up to date

Click **Check for Updates** (Settings page, bottom of the left sidebar). It:
- checks GitHub for a newer version and, if there is one, installs it and
  restarts NoDiCE into it;
- says **"You're up to date"** when there's nothing new;
- gives a plain message if there's no internet or something goes wrong, and
  **leaves your files exactly as they were**.

It updates the app code only — your saved logs, CSVs and `.ecu` parameter files
are never overwritten. (It works because your NoDiCE folder is the GitHub
Desktop clone, so it can pull straight from GitHub using the sign-in GitHub
Desktop already set up.)

### (Optional) command-line fallback

The same adapter detection and a listen-only CAN sniffer also exist as scripts
(`python scripts\detect_adapter.py`, `python scripts\sniff_can.py`). You don't
need these — the window is the normal way in.

---

## Light / dark mode

Settings → Appearance: **Light**, **Dark** (the default) or **System**, which
follows Windows' own light / dark setting and switches with it. Tables, plots
and popups all follow it. Your choice is remembered.

## DTCs tab

**Read codes** asks the engine ECU, using standard OBD-II (the same requests a
generic scan tool sends, on the HS bus), for:

- stored, pending and permanent trouble codes, each with a plain-English title,
  description and common causes (text from the public-domain
  [OBDex](https://github.com/foerbsnavi/OBDex) list; Volvo-specific P1xxx codes
  say "manufacturer-specific");
- the freeze frame (engine values saved when a code set);
- emissions readiness (check-engine light, and which monitors have completed).

It also reads Volvo's own code list over D2 (`AE 11`). Volvo's text for those
isn't public, so they're shown as numbers.

**Clear codes** clears both (OBD-II mode 04 and D2 `AF 11`). Ignition on, engine
off. Clearing resets readiness to "not ready" for a few drive cycles.

## CAN tab

Connect to watch every frame on the HS bus (and MS when your pins allow), as a
running list or one row per ID with count and period. Filter by ID, pause,
and save to CSV. Build a frame (ID, 29-bit or 11-bit, up to 8 data bytes) and
send it once or repeat it every N ms; double-click a frame to copy it into the
sender.

## CAN traffic logs

Every Read and Flash records each CAN frame it sends and receives, with the
step it belongs to, in `%LOCALAPPDATA%\NoDiCE\can-logs` (newest 20 kept).
Settings → **CAN traffic logs** shows them, opens the folder, or turns
recording off. Send one along when a read or flash fails.

A Flash log has every frame. A whole Read sends millions of frames (a full
log would be ~380 MB), so a Read log keeps the first 25,000 and the last
25,000 frames, which covers the setup and whatever happened at the end.

## Read speed (P1 ME9.0)

The ME9 bootloader has no read command, so each byte comes from its
checksum command (0xB4). The old way asked "set address" + "checksum of one
byte" for every byte. Since v0.3.8 NoDiCE keeps one address and asks for a
running checksum, and each byte is the difference of two answers: about one
request per byte instead of two (and no buffer clear in between). The sum
can't tell 0x00 from 0xFF in a run, so those bytes are still read the exact
way. Every 4 KB block is checked against one checksum of the whole block
from the ECU; a block that doesn't match is read again the old way.

## Battery voltage

The battery voltage the adapter sees on the OBD port is shown at the bottom of
the left sidebar on every page (green good, amber okay, red low; `--` when no
adapter is connected). Click it for a live meter.

- Starting a Read or Flash below **11.2 V** suggests connecting a charger
  ("Ignore -RISKY" starts anyway; the button turns into "Close" once the
  voltage is back up).
- If it drops below 11.2 V during a Read or Flash, the meter pops up. **Pause**
  stops between write blocks (the ME9 bootloader has no idle timeout, so it
  just waits) while you connect power; **Resume** carries on.
- The reading shares the adapter with the running job, one driver call at a
  time, every 2 seconds, so it never interrupts a job.

## CAN Baud Rate

Connection → CAN Baud Rate: "Default (platform)" (500000 on P1) or 500000 /
250000 / 125000. The old command-line flasher crashed whenever a baud rate was
typed (`-b`): it stored the number as one integer type and read it back as
another, so only the built-in default worked. NoDiCE passes the chosen speed
straight to the adapter. The old list's 57600/38400/19200/9600 are K-line
speeds that CAN can't run at, so they're left out.

## How it's organised (plain overview)

```
NoDiCE.bat                 <- double-click to open the window
Create Desktop Shortcut.bat <- double-click once for a Desktop icon
app.py                      same as the .bat, for `python app.py`
assets/nodice.ico          the program icon
nodice/
  ui/           the window you see (app.py, liveplot.py, param_dialog.py, theme.py)
  operations.py the actions behind every button (identify, log, read, flash...)
  updater.py    the "Check for Updates" button (pull latest from GitHub + restart)
  bootstrap.py  first-run install of the window + plotting packages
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

- Reading, logging, identifying, waking and testing are **read-only /
  listen-only** on the car side — they cannot damage an ECU.
- **Flash** is the only action that *writes* to the ECU. It checks the file
  and asks you to confirm before doing anything; a backup read first is
  optional. Its P1 ME9.0 sequence follows the bootloader's own code but has
  not been proven on a real car yet.
- This is built for a **P1 / Bosch ME9.0** car. Other platforms are not
  supported yet and are not assumed to work.

## Status

Complete first version of the program, built in one pass from the old tool's
P1/D2 logic — ready to run and then debug on the car together.

The window is now styled to match your **v1.5.0** UI (dark sidebar, colored
buttons) with the full Logger restored (parameters table, Live Plot, Live Log,
Min/Max, Connect/Disconnect, CSV recording), plus a one-click **Check for
Updates** button.

What's wired up: Connection (detect/identify), Logger (register + live values +
CSV), Read/dump, Flash (with checksum check + confirm), Checksum, Wakeup, Test. The byte-level
pieces (D2 framing, VBF parsing, value scaling, request/response) are covered by
tests that pass. The updater's GitHub check/pull logic was verified against the
live repo.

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
