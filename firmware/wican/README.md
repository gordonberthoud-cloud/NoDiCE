# Flashing, reading and logging a P1 ME9.0 with a WiCAN Pro

The WiCAN Pro can run a script by itself. So a flash or a read carries on if
the phone or laptop disconnects, and logging doesn't suffer from Bluetooth's
delay.

**Status: tested only against NoDiCE's pretend ECU. It has never run on a real
WiCAN Pro or a real ECU.** NoDiCE's fast loader has
read a real ECU correctly (2026-12-21) but has not written one yet.

**Flash a spare ECU the first time.** Before a flash the script asks the
car's central module for the VIN. If it answers, the script stops, NoDiCE says
the ECU is in a car and what that means, and only goes on after a yes.

## In a car

The job is the same as on the bench. What is different:

- Both buses are put to sleep and woken, as with the wired adapter: the engine
  bus (pins 6 and 14) and the body bus (pins 3 and 11, 125 kbit/s). The body
  bus goes through the WiCAN's second CAN chip, which takes 0.25 to 0.6 s per
  message, so the start takes about 6 seconds instead of 2. NoDiCE sets the
  dash clock afterwards, as after a wired job, if it's connected by then.
- While an ECU is written, the WiCAN lets nothing but the script on the buses,
  and the script only reaches the engine bus. This lock opens when the script
  ends. So the car is woken just after that: by NoDiCE if it's connected, and
  by the WiCAN itself within about 10 seconds if not. For that, NoDiCE adds a
  timer and a rule to the WiCAN ("NoDiCE wake"), which run
  `nodice_wake.be`. It reads `/sd/nodice/asleep` to know whether there is
  anything to wake.
- A flash that fails wakes the car in the same way. The ECU then waits in its
  own bootloader and the car doesn't start: leave the ignition on and flash
  again. If the WiCAN can't finish, unplug it and flash with the wired adapter.
- One case is left where the car stays asleep until NoDiCE is connected: when
  the WiCAN itself loses power or restarts while it writes, or is stopped and
  then loses the PC at once. It comes back locked and runs no rules. NoDiCE
  opens the lock when you press Wake buses or Flash.
- Connect a battery charger. Under 11.2 V NoDiCE shows the same voltage popup
  as with the wired adapter, and you decide. The WiCAN's power saving would
  switch it off after 5 minutes under 13.1 V, so NoDiCE asks it to stay awake
  for 2 hours. Under 11.9 V it can still switch off while the file is being
  sent or compared, but not while it writes.

In NoDiCE: Connection page, pick **Wireless**, Search, then use the Flasher
page (Read, Compare, Flash, Wake buses) and the Logger page as usual.

Order for the first tests: Detect, log, read, compare that read with the ECU,
then flash a spare ECU.

| File | What it is |
|---|---|
| `nodice/data/wican/p1_me9_flash.be` | the script that flashes, compares and reads on the WiCAN |
| `nodice/data/wican/nodice_wake.be` | wakes the car after a job, run by a rule on the WiCAN |
| `nodice/data/wican/p1_me9_log.be` | the script that logs |
| `nodice/wican_log.py` | the Logger page's side of it |
| `nodice/wican.py` | turns a 2 MB image into the job file the script reads |
| `nodice/wican_link.py` | finds a WiCAN, checks its settings, sends the job, follows the run |
| `nodice/wican_j2534.py` | the WiCAN as an ordinary adapter, for everything else |
| `nodice/ble_http.py` | the WiCAN's web API and its other streams over Bluetooth |
| `nodice/ui/wireless.py` | the Wired / Wireless choice and the buttons |
| `berry_host.c`, `prelude.be`, `Makefile` | run the script on a PC for the tests |
| `tests/wican_host.py`, `tests/test_wican.py` | the pretend WiCAN and the tests |
| `tests/wican_adapter_host.py`, `tests/test_wican_adapter.py` | the pretend WiCAN as an adapter, and a pretend car with two buses |
| `tests/wican_server.py`, `tests/test_wican_link.py`, `tests/test_wican_log.py` | its web API, and the tests of NoDiCE's side |

## Everything else: the WiCAN as an ordinary adapter

Whatever works with a wired adapter works with a WiCAN. Reading, flashing and
logging the P1 engine ECU are done by the scripts above. All other jobs run the
wired adapter's own code, and `nodice/wican_j2534.py` stands in for the J2534
driver: Identify, Test connection, fault codes, Set clock, the dash buttons,
Find / Listen to body bus, the timing test, the CAN bus page, the Haldex
channels, other ECUs and other platforms. New features need nothing extra.

- **Engine bus** (pins 6 and 14): the WiCAN's J2534 server, over TCP port 6809
  or Bluetooth (FFF5 / FFF6). Every frame comes with the WiCAN's own time stamp.
- **Body bus** (pins 3 and 11): typed commands to its second CAN chip, over the
  WebSocket `/ws/obd` or Bluetooth (FFF1 / FFF2). About ten sends a second. It
  also hears that bus, which the MongoosePro doesn't. Commands that write to
  the chip's memory are never used.

What to expect:

- Over Wi-Fi it should be close to wired. Over Bluetooth, MeatPi measured about
  a quarter of a second per request, so jobs with many small questions are slower,
  and passive logging can miss frames if the chosen channels are busy.
- These jobs run from the PC. If the connection drops, they stop, like a wired
  adapter that is unplugged. That matters most when flashing another ECU
  than the P1 engine ECU: stay close.
- The CAN speed is one of the WiCAN's settings, and changing it restarts the
  WiCAN. NoDiCE asks first, for example for a car with a 250 kbit/s bus.

## Which loader

The Flasher page has the same choices with a WiCAN as with a wired adapter,
and Read and Flash use the loader that is picked there:

- **Volvo (stock)**: the steps of the wired flash, one for one. It erases
  everything, writes everything that isn't blank and checks a sum of every
  64 KB at the end. If it's cut short, the next try starts from the beginning.
  It has flashed a real car with the wired adapters, never from a WiCAN.
- **NoDiCE fast**: see below. Only writes what differs and can pick up where
  it stopped.

Compare is there with NoDiCE fast only, wired too. Changing loaders after a
flash that was cut short is fine.

## What a flash does with NoDiCE fast

1. Checks the job file, looks whether it's in a car, puts both buses to sleep, starts the ECU's own
   bootloader and loads NoDiCE's fast loader into its memory.
2. Compares every block with the file. Nothing has been changed so far.
3. Locks the WiCAN, erases the block with the "software complete" marker, then
   erases and writes the blocks that differ, 4 KB at a time. Each 4 KB has a
   CRC and an answer, and is sent again if anything got lost.
4. Compares every block again, writes the marker block last. Then the car is woken.

The boot area (0x000000-0x01FFFF) and the 0x090000 block are only written when
"Allow boot area writes" is ticked for that flash, as with a wired adapter. If
the WiCAN loses power while it writes there, the ECU has to be fixed on the
bench.

If it is cut short, keep the ECU powered and start the same job again: blocks
that are already right are skipped. If the ECU lost power too, the missing
marker keeps it in its bootloader, and the same job works from there.

## What a read does

With NoDiCE fast: the same start, then the script asks for 768 bytes at a time (the WiCAN keeps
128 received frames, these are 111) and saves them to the card in pieces of
128 KB. The ECU calculates a CRC-32 of each piece, and NoDiCE checks it after
fetching the piece. Nothing is written to the ECU.

With Volvo (stock): that loader can only add bytes up, so the script asks for
a sum for each byte, as the wired tool does, and checks every 4 KB against
one more sum. A whole read took 49 minutes with a wired adapter; it hasn't been
timed on a WiCAN. A script may run for an hour at most. If the read needs
longer, the script stops in time and wakes the car, and NoDiCE starts it again
for the rest, so NoDiCE has to stay open for such a read.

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
- J2534 server on. Over your home Wi-Fi also "allow LAN", and then anything on
  that network can reach the car through the WiCAN. It isn't needed over
  Bluetooth or the WiCAN's own Wi-Fi.
- CAN on, 500 kbit/s. Script engine on, "Allow ECU flashing" on.
- `max_runtime_ms` of the script engine at 3600000. The default of 10 seconds
  would stop the script during the checks, before anything is written.
- Rules on, with a 10 second timer called `nodice` and the rule "NoDiCE wake".
  Rules and timers of your own stay as they are.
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
