# Flashing, reading and logging a P1 ME9.0 with a WiCAN Pro

The WiCAN Pro can run a script by itself. So a flash or a read carries on if
the phone or laptop disconnects, and logging doesn't suffer from Bluetooth's
delay.

**Status: tested only against NoDiCE's pretend ECU. It has never run on a real
WiCAN Pro or a real ECU.** The fast loader it depends on has
read a real ECU correctly (2026-12-21) but has not written one yet.

**Flash a spare ECU the first time.** Before a flash the script asks the
car's central module for the VIN. If it answers, the script stops, NoDiCE says
the ECU is in a car and what that means, and only goes on after a yes.

## In a car

The job is the same as on the bench. What is different:

- Only the engine bus (pins 6 and 14) is put to sleep and woken. That was
  enough when a Tactrix flashed the car on 2026-12-21 (5:25, dash mostly dark
  meanwhile, back by itself). The dash clock isn't set.
- The WiCAN does reach the body bus (pins 3 and 11, 125 kbit/s), through its
  second CAN chip. That one takes 0.25 to 0.6 s per send and is locked while
  an ECU is written, so a script that put the body bus to sleep couldn't wake
  it at the end of a flash. That's why it leaves that bus alone. NoDiCE uses
  it for **Wake buses**, and after a job that was stopped.
- Connect a battery charger. The WiCAN's power saving would switch it off
  after 5 minutes under 13.1 V, so NoDiCE asks it to stay awake for 2 hours.
  Under 11.9 V it goes to sleep regardless, so NoDiCE doesn't start a flash
  under 12 V.
- After a flash that stopped part-way the engine bus stays asleep, the dash
  stays dark and the car doesn't start. Leave the ignition on and flash again.
  The central module is asleep then, so the script can't tell it's in a car
  and NoDiCE doesn't ask again. If the WiCAN can't finish, unplug it and flash
  with the wired adapter.

In NoDiCE: Connection page, pick **Wireless**, Search, then use the Flasher
page (Read, Compare, Flash, Wake buses) and the Logger page as usual.

Order for the first tests: Detect, log, read, compare that read with the ECU,
then flash a spare ECU.

| File | What it is |
|---|---|
| `nodice/data/wican/p1_me9_flash.be` | the script that flashes, compares and reads on the WiCAN |
| `nodice/data/wican/p1_me9_log.be` | the script that logs |
| `nodice/wican_log.py` | the Logger page's side of it |
| `nodice/wican.py` | turns a 2 MB image into the job file the script reads |
| `nodice/wican_link.py` | finds a WiCAN, checks its settings, sends the job, follows the run |
| `nodice/ble_http.py` | the WiCAN's web API over Bluetooth |
| `nodice/ui/wireless.py` | the Wired / Wireless choice and the buttons |
| `berry_host.c`, `prelude.be`, `Makefile` | run the script on a PC for the tests |
| `tests/wican_host.py`, `tests/test_wican.py` | the pretend WiCAN and the tests |
| `tests/wican_server.py`, `tests/test_wican_link.py`, `tests/test_wican_log.py` | its web API, and the tests of NoDiCE's side |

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

## What a read does

The same start, then the script asks for 768 bytes at a time (the WiCAN keeps
128 received frames, these are 111) and saves them to the card in pieces of
128 KB. The ECU calculates a CRC-32 of each piece, and NoDiCE checks it after
fetching the piece. Nothing is written to the ECU.

## What logging does

The script gives the ECU the same list as the wired Logger, asks for the
values every 50 ms and puts each sample with its time in the run's log, which
holds 96 lines. NoDiCE fetches them about 6 times a second. After 30 minutes
the script ends and NoDiCE starts it again, so it also stops by itself when
the PC is gone. It needs no memory card.

## WiCAN settings it needs

NoDiCE checks these and offers to change them (all but the first line).
Bluetooth has to be switched on once on the WiCAN's own web page, with a
passkey of your choice, and the WiCAN paired in Windows' Bluetooth settings.

- Firmware 6.0.0-beta.17 or newer, a memory card formatted as FAT32. Cards over
  32 GB come as exFAT, which it can't read: format them on its own web page.
- CAN on, 500 kbit/s. Script engine on, "Allow ECU flashing" on.
- `max_runtime_ms` of the script engine at 3600000. The default of 10 seconds
  would stop the script during the checks, before anything is written.
- Start it as an async run:
  `POST /api/scripts/run {"path": "/sd/nodice/p1_me9_flash.be", "async": true,
  "params": {"job": "/sd/nodice/job", "mode": "flash", "where": "bench"}}`
  (`"car"` for one in a car). Without `mode` it only compares. The job lies there in parts (`job.0`,
  `job.1`, ...) because the WiCAN takes files of 2 MB at most.

## Tests

    make -C firmware/wican            # once: fetches the script language
    python -m pytest tests/test_wican.py tests/test_wican_link.py tests/test_wican_log.py

The pretend WiCAN is written from MeatPi's documentation. None of their code
is used here: it is under the GPL and AGPL.
