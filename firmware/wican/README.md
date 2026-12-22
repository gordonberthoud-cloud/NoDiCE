# Flashing a P1 ME9.0 from a WiCAN Pro

The WiCAN Pro can run a script from its memory card and finish a flash by
itself, so it doesn't matter if the phone or laptop disconnects.

**Status: tested only against NoDiCE's pretend ECU. It has never run on a real
WiCAN Pro or a real ECU.** The fast loader it depends on has
read a real ECU correctly (2026-12-21) but has not written one yet.

**Use a spare ECU the first time.** Before anything else the script asks the
car's central module for the VIN. If it answers, the script stops, NoDiCE says
the ECU is in a car and what that means, and only goes on after a yes.

## In a car

The job is the same as on the bench. What is different:

- The WiCAN only reaches the engine bus, so only that one is put to sleep and
  woken. That was enough when a Tactrix flashed the car on 2026-12-21 (5:25,
  dash mostly dark meanwhile, back by itself). The dash clock isn't set.
- Connect a battery charger. The WiCAN's power saving would switch it off
  after 5 minutes under 13.1 V, so NoDiCE asks it to stay awake for 2 hours.
  Under 11.9 V it goes to sleep regardless, so NoDiCE doesn't start a flash
  under 12 V.
- After a flash that stopped part-way the engine bus stays asleep, the dash
  stays dark and the car doesn't start. Leave the ignition on and flash again.
  The central module is asleep then, so the script can't tell it's in a car
  and NoDiCE doesn't ask again. If the WiCAN can't finish, unplug it and flash
  with the wired adapter.

In NoDiCE: Connection page, pick **Wireless**, Search, then use Flash and
Compare on the Flasher page as usual.

| File | What it is |
|---|---|
| `nodice/data/wican/p1_me9_flash.be` | the script that runs on the WiCAN |
| `nodice/wican.py` | turns a 2 MB image into the job file the script reads |
| `nodice/wican_link.py` | finds a WiCAN, checks its settings, sends the job, follows the run |
| `nodice/ble_http.py` | the WiCAN's web API over Bluetooth |
| `nodice/ui/wireless.py` | the Wired / Wireless choice and the buttons |
| `berry_host.c`, `prelude.be`, `Makefile` | run the script on a PC for the tests |
| `tests/wican_host.py`, `tests/test_wican.py` | the pretend WiCAN and the tests |
| `tests/wican_server.py`, `tests/test_wican_link.py` | its web API, and the tests of NoDiCE's side |

## What a flash does

1. Checks the job file, looks whether it's in a car, puts the engine bus to sleep, starts the ECU's own
   bootloader and loads NoDiCE's fast loader into its memory.
2. Compares every block with the file. Nothing has been changed so far.
3. Locks the WiCAN, erases the block with the "software complete" marker, then
   erases and writes the blocks that differ, 4 KB at a time. Each 4 KB has a
   CRC and an answer, and is sent again if anything got lost.
4. Compares every block again, writes the marker block last, wakes the ECU.

The boot area (0x000000-0x01FFFF) and the 0x090000 block are never written.

If it is cut short, keep the ECU powered and start the same job again: blocks
that are already right are skipped. If the ECU lost power too, the missing
marker keeps it in its bootloader, and the same job works from there.

## WiCAN settings it needs

NoDiCE checks these and offers to change them (all but the first line).
Bluetooth has to be switched on once on the WiCAN's own web page, with a
passkey of your choice, and the WiCAN paired in Windows' Bluetooth settings.

- Firmware 6.0.0-beta.17 or newer, a memory card formatted as FAT32. Cards over
  32 GB come as exFAT, which it can't read: format them on its own web page.
- CAN on, 500 kbit/s. Script engine on, "Allow ECU flashing" on.
- `max_runtime_ms` of the script engine at 300000. The default of 10 seconds
  would stop the script during the checks, before anything is written.
- Start it as an async run:
  `POST /api/scripts/run {"path": "/sd/nodice/p1_me9_flash.be", "async": true,
  "params": {"job": "/sd/nodice/job", "mode": "flash", "where": "bench"}}`
  (`"car"` for one in a car). Without `mode` it only compares. The job lies there in parts (`job.0`,
  `job.1`, ...) because the WiCAN takes files of 2 MB at most.

## Tests

    make -C firmware/wican            # once: fetches the script language
    python -m pytest tests/test_wican.py tests/test_wican_link.py

The pretend WiCAN is written from MeatPi's documentation. None of their code
is used here: it is under the GPL and AGPL.
