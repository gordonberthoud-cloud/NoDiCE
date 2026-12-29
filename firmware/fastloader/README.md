# NoDiCE fast loader (P1 Bosch ME9.0)

NoDiCE's own replacement for Volvo's secondary bootloader. It is uploaded into the ECU's RAM at 0x7F81D0 through the
ECU's primary bootloader (PBL), exactly like Volvo's, and started the same way. Nothing is stored in the ECU: the
end-of-job wake-up (`FF C8`) or a power cycle restarts the ECU normally.

Design write-up: https://claude.ai/artifact/85x9nbGk5G6ApiVBgYJ3Ji

## What it does

| Command | |
| --- | --- |
| Hello / Peek / Ident | loader version, PBL flash-type byte, receive buffers, any 32-bit word, flash chip ID |
| Read | streams any range of the 2 MB external flash, internal flash or RAM, 4 KB blocks with a CRC-32 each |
| CRC | CRC-32 of a range, computed in the ECU (used to compare the ECU with a file block by block) |
| Erase | one flash block (8 x 8 KB, 31 x 64 KB), real chip status reported, skips blank blocks |
| Write | 4 KB blocks with a CRC each, programmed word by word and read back; refuses 0 -> 1 bits |
| Unlock boot | allows erase/write of 0x0-0x1FFFF and 0x90000-0x9FFFF for this session only |
| Reset | restarts the ECU (`FF C8` does too) |

Frame layout and codes: `src/protocol.h` (PC side: `nodice/fastloader.py`).

Safety rules built into the loader itself:

* the boot block (the PBL) and the 0x90000 block (flash-driver code the boot block calls) need "Unlock boot";
* before its first change of any kind (erase or write) it clears the PBL's "software valid" marker 1 (address from the
  PBL's table at 0x7F8084), so an interrupted flash leaves the ECU waiting in its bootloader; erasing 0x1E0000 also
  clears marker 2 (0x7F8088). NoDiCE rewrites marker 1's block as the last step of every flash, after marker 2's;
* writes only to the ST M58BW016 (maker 0x20, device 0x8835) with PBL flash type 4; anything else is refused.

## Where things come from

Register addresses and flash commands are the ones Volvo's loader uses on this ECU (decoded in the "Decode ME9
bootloader" work): TouCAN at 0x707080 (MB0 transmit, MB1 receive, IDs set up by the PBL; the loader adds MB2-MB13 as
extra receive buffers), software watchdog 0x6FC00E (0x556C, 0xAA39), BR0 write-protect at 0x6FC100, flash commands
0x50/0x40 (program), 0x50/0x20/0xD0 (erase), 0x90 (ID), 0xFF (read), status bit 0x80 ready / 0x3A errors. The code is
written from scratch; no bytes of Volvo's loader are copied.

## Building

    sudo apt-get install gcc-powerpc-linux-gnu binutils-powerpc-linux-gnu
    make            # build/fastloader.bin (about 5 KB; must end below 0x7FAC00)
    make install    # copy it to nodice/data/fastloader/ (what the app ships)
    make sim        # the pretend ECU for tests (any C compiler)

`tests/test_fastloader.py` runs the real `src/loader.c` against `sim/hal_sim.c` (simulated flash chip and CAN
controller, frames lost or out of order on purpose). The "Fast loader" GitHub workflow builds the image, checks the
shipped copy matches, and runs those tests.

## Proven on a real ECU

On a P1 ME9.0 in a car, over a MongoosePro (v0.6.3, 2026-12-29):

* Read: all 2 MB, byte for byte the same as the file that was flashed, about 1:20.
* Compare: 0 blocks for the file on the ECU, exactly the expected blocks for another one.
* Flash of changed blocks: 0x1C0000 and 0x1D0000 erased and rewritten, 0x1B0000 (marker 1) last. 23 seconds in all,
  nothing sent twice; a read afterwards matched the file and the car started normally.

## Not yet proven on a real ECU

Tested against the pretend ECU only:

* a full rewrite, a flash that changes 0x1E0000, and a small patch that needs no erase;
* boot area writes (spare ECU on the bench only, with an identical boot block first);
* recovery from an interrupted flash, and "Wait for power-up";
* flashing over a wireless adapter.
