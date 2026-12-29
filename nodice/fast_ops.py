"""Read / compare / flash with NoDiCE's own fast loader (P1 ME9.0 only).

The same outline as operations.dump_regions / flash_firmware -- sleep the
buses, enter the primary bootloader, load a loader, work, ALWAYS wake the
buses -- but with NoDiCE's loader (see fastloader.py) instead of Volvo's.
Volvo's loader stays available (and is the default) on the Flasher page.
"""

import os

from . import fastloader as fl
from .operations import (D2Connection, _Steps, _new_recorder, _sleep_buses, _wake_buses,
                         READ_LOG_FRAMES)
from .can.traffic import noting
from .platforms import p1
from .protocols import d2

FULL = (0x000000, fl.FLASH_SIZE)
# What Volvo's loader writes: everything but the boot block and the 0x90000 block.
NORMAL_AREA = ((0x020000, 0x090000), (0x0A0000, fl.FLASH_SIZE))
# Above this many changed blocks, don't read each one back first: just erase it.
READ_BACK_LIMIT = 8


def _session(device, ecu_addr, pins, kind, on_status, max_frames=None):
    if ecu_addr != p1.ECM_ADDRESS:          # it's ME9.0 code: never load it into another module
        raise ValueError(f"The NoDiCE fast loader is only for the engine ECU (0x7A), not 0x{ecu_addr:02X}.")
    rec = _new_recorder(kind, max_frames=max_frames)
    return rec, noting(rec, on_status)


def _enter(conn, ecu_addr, step, on_status):
    if conn.ms_error:
        on_status(f"(MS bus not opened: {conn.ms_error}; using HS only)")
    step("Putting the network to sleep")
    _sleep_buses(conn, on_status)
    step(f"Entering the bootloader of ECU 0x{ecu_addr:02X}")
    d2.bootloader.start_pbl(conn.can, ecu_addr, on_status)
    step("Uploading NoDiCE's fast loader")
    loader = fl.start(conn.can, ecu_addr, on_status)
    loader.small_pieces = getattr(conn.device, "small_pieces", False)
    return loader


def fast_read(device, ecu_addr, out_path, regions=(FULL,), pins=p1.PINS_DEFAULT,
              on_status=None, on_progress=None, should_stop=None):
    """Read [start, end) regions into a 2 MB image file. Read-only.

    Default: the whole 2 MB external flash, boot block and 0x90000 included.
    """
    on_status = on_status or (lambda m: None)
    on_progress = on_progress or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    for lo, hi in regions:
        if lo < 0 or hi > fl.FLASH_SIZE or lo % fl.UNIT or hi % fl.UNIT or hi <= lo:
            raise ValueError(f"Can't read 0x{lo:X}-0x{hi - 1:X} with the fast loader: "
                             "it reads the 2 MB flash in 256-byte steps.")
    rec, on_status = _session(device, ecu_addr, pins, "Read", on_status, READ_LOG_FRAMES)
    step = _Steps(on_status, 4 + len(regions))
    image = bytearray(b"\xFF" * fl.FLASH_SIZE)
    try:
        with D2Connection(device, pins, with_ms=True, recorder=rec) as conn:
            try:
                loader = _enter(conn, ecu_addr, step, on_status)
                for lo, hi in regions:
                    if should_stop():
                        break
                    step(f"Reading 0x{hi - lo:X} bytes from 0x{lo:X}")
                    data = loader.read(lo, hi - lo, on_progress, should_stop)
                    image[lo:lo + len(data)] = data
                with open(out_path, "wb") as fh:
                    fh.write(bytes(image))
                on_status(f"Saved {len(image)} bytes to {out_path}"
                          + (" (stopped early: the rest is 0xFF)" if should_stop() else ""))
                if loader.resends:
                    on_status(f"({loader.resends} block(s) had to be sent again.)")
            finally:
                step("Waking the network")
                _wake_buses(conn, on_status)
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()
    return len(image)


# P1 ME9.0 EEPROM: a separate 1 KB serial chip (95080 type) on the CPU's SPI
# bus. The boot code (0x17698) and the engine software (0x35F28) both read it
# there. Up to v0.6.3 NoDiCE looked at 0x400000, the address bFlash's .bdc files
# tag this data with; on the car that is a copy of the main flash (2026-12-29).
def fast_read_eeprom(device, ecu_addr, out_path, pins=p1.PINS_DEFAULT,
                     on_status=None, on_progress=None, should_stop=None):
    """Read the 1 KB EEPROM data into its own file (bFlash's .bdc layout,
    without the tag). Read-only. Returns the number of bytes saved."""
    on_status = on_status or (lambda m: None)
    on_progress = on_progress or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    size = fl.EE_SIZE
    rec, on_status = _session(device, ecu_addr, pins, "EEPROM", on_status)
    step = _Steps(on_status, 5)
    try:
        with D2Connection(device, pins, with_ms=True, recorder=rec) as conn:
            try:
                loader = _enter(conn, ecu_addr, step, on_status)
                step(f"Reading the EEPROM chip ({size} bytes)")
                info = loader.eeprom_info()
                on_status(f"(CPU ID 0x{info['cpu_id']:08X}, EEPROM on chip select {info['select']}, "
                          f"chip status 0x{info['status']:02X}.)")
                data = loader.read(fl.EE_BASE, size, on_progress, should_stop)
                if len(data) != size or should_stop():
                    raise fl.FastLoaderError("Stopped before the EEPROM data was read -- nothing saved.")
                if len(set(data)) == 1:
                    raise fl.FastLoaderError(
                        f"The EEPROM chip didn't answer (every byte came back 0x{data[0]:02X}) -- nothing "
                        "saved, and nothing was changed on the ECU. Please send the CAN log so this can be fixed.")
                if data != loader.read(fl.EE_BASE, size):
                    raise fl.FastLoaderError(
                        "Reading the EEPROM twice gave two different answers -- nothing saved, and nothing was "
                        "changed on the ECU. Please send the CAN log so this can be fixed.")
                with open(out_path, "wb") as fh:
                    fh.write(data)
                on_status(f"Saved {len(data)} bytes of EEPROM data to {out_path}")
                good = fl.eeprom_valid_blocks(data)
                if good >= 3:
                    on_status(f"Read twice, the same both times; {good} of its blocks have a right checksum.")
                else:
                    on_status("WARNING: read twice, the same both times, but the checksums inside aren't the ones "
                              "NoDiCE knows. Don't rely on this file yet; please send it with the CAN log.")
            finally:
                step("Waking the network")
                _wake_buses(conn, on_status)
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()
    return size


def load_full_image(path):
    """A full 2 MB .bin, as bytes (a bFlash .bdc's trailer is dropped)."""
    with open(path, "rb") as fh:
        raw = fh.read()
    if len(raw) < fl.FLASH_SIZE:
        raise ValueError(
            f"The fast loader flashes a complete 2 MB (0x200000-byte) .bin that starts at "
            f"address 0 -- this file is 0x{len(raw):X} bytes.")
    return raw[:fl.FLASH_SIZE]


def candidate_blocks(allow_boot=False):
    """Flash blocks the fast loader may write: the normal area, plus the boot
    block and the 0x90000 block only when boot writes are allowed."""
    out = []
    for lo, hi in fl.flash_blocks():
        normal = any(lo >= a and hi <= b for a, b in NORMAL_AREA)
        if normal or allow_boot:
            out.append((lo, hi))
    return out


def plan_flash(loader, image, allow_boot=False, on_status=None, on_progress=None):
    """Compare the ECU with the image block by block and decide what to do.

    Returns (steps, compared): steps in the order to run them.
    """
    on_status = on_status or (lambda m: None)
    on_progress = on_progress or (lambda n: None)
    blocks = candidate_blocks(allow_boot)
    differ = []
    for lo, hi in blocks:
        if loader.crc(lo, hi - lo) != fl.crc32(image[lo:hi]):
            differ.append((lo, hi))
    on_status(f"{len(differ)} of {len(blocks)} flash blocks differ from the file.")
    for lo, hi in differ:
        if fl.is_protected(lo, hi) and image[lo:hi] == b"\xFF" * (hi - lo):
            raise ValueError(
                f"The file is blank (all 0xFF) in the boot-critical block 0x{lo:X}-0x{hi - 1:X}. "
                "That usually means the file came from a read that couldn't see that area. "
                "Nothing was written. Use a full read made with NoDiCE's fast loader or your bench tool.")
    steps = []
    read_back = len(differ) <= READ_BACK_LIMIT
    for lo, hi in blocks:
        new = bytes(image[lo:hi])
        if (lo, hi) not in differ:
            steps.append(fl.FlashStep(lo, hi, "skip", [], "already the same"))
            continue
        old = loader.read(lo, hi - lo, on_progress) if read_back else None
        steps.append(fl.plan_block(lo, hi, new, None, old))
    marker1 = loader.peek(fl.PBL_TABLE + 4)
    marker2 = loader.peek(fl.PBL_TABLE + 8)
    steps = fl.finalize_plan(steps, image, marker1, marker2)
    for s in steps:
        if s.action != "skip" and fl.is_protected(s.lo, s.hi) and not allow_boot:
            raise ValueError(f"Block 0x{s.lo:X} is boot-critical and boot writes aren't allowed.")
    return [s for s in steps if s.action != "skip"], len(blocks)


def describe(steps):
    """One line per block for the log."""
    lines = []
    for s in steps:
        what = {"erase": "erase + write", "program": "write only (no erase)"}[s.action]
        lines.append(f"  0x{s.lo:06X}-0x{s.hi - 1:06X}: {what}, 0x{s.bytes:X} bytes ({s.reason})")
    return lines


def fast_flash(device, ecu_addr, firmware_path, pins=p1.PINS_DEFAULT, allow_boot=False,
               compare_only=False, on_state=None, on_status=None, on_progress=None,
               should_stop=None, pause_point=None, on_plan=None, on_address=None):
    """Smart flash with NoDiCE's loader. WRITES (unless compare_only) -- the UI confirms first.

    Only blocks that differ from the file are touched: a block whose change
    only clears bits is written without erasing; any other changed block is
    erased and rewritten. The block holding the first 'software valid' marker
    is rewritten as the last step of every flash (see finalize_plan). Every
    written block is read back by the loader, and at the end every block is
    compared with the file again by CRC.
    """
    on_state = on_state or (lambda s: None)
    on_status = on_status or (lambda m: None)
    on_progress = on_progress or (lambda n: None)
    should_stop = should_stop or (lambda: False)
    image = load_full_image(firmware_path)       # checks before touching the car

    rec, on_status = _session(device, ecu_addr, pins, "Compare" if compare_only else "Flash", on_status)
    step = _Steps(on_status, 5 if compare_only else 7)
    result = {"written": False, "steps": [], "bytes": 0}
    try:
        with D2Connection(device, pins, with_ms=True, recorder=rec) as conn:
            try:
                on_state("start_pbl")
                loader = _enter(conn, ecu_addr, step, on_status)
                if not compare_only:
                    # Compare only reads, so it leaves the chip alone entirely.
                    chip = loader.ident()
                    if (chip["manufacturer"], chip["device"]) != (0x20, 0x8835):
                        raise fl.FastLoaderError(
                            f"Unexpected flash chip (maker 0x{chip['manufacturer']:02X}, device "
                            f"0x{chip['device']:04X}); NoDiCE's loader only writes the ST M58BW016.")
                on_state("compare")
                step("Comparing the ECU with the file")
                steps, compared = plan_flash(loader, image, allow_boot, on_status)
                result["steps"] = steps
                result["bytes"] = sum(s.bytes for s in steps)
                if on_plan is not None:
                    on_plan(result["bytes"])
                for line in describe(steps):
                    on_status(line)
                if compare_only:
                    on_status("The ECU already matches the file." if not steps else
                              f"{len(steps)} block(s) would be written. Nothing was changed.")
                    return result
                if not steps:
                    on_status("The ECU already matches the file: nothing to write.")
                    step("Nothing to write")
                    step("Nothing to verify")
                    return result
                if should_stop():
                    on_status("Stopped before writing -- nothing was changed.")
                    return result
                if allow_boot and any(fl.is_protected(s.lo, s.hi) for s in steps):
                    loader.unlock_boot()
                    on_status("Boot area writes unlocked for this session.")
                on_state("write")
                step(f"Writing {len(steps)} block(s), 0x{result['bytes']:X} bytes")
                from .progress_addr import track_address
                write_progress = track_address([(a, len(d)) for s in steps for a, d in s.writes],
                                               on_progress, on_address)
                for s in steps:
                    if s.action == "erase":
                        on_status(f"Erasing 0x{s.lo:X}...")
                        loader.erase(s.lo)
                    for addr, data in s.writes:
                        loader.write(addr, data, write_progress, pause_point)
                result["written"] = True
                on_state("verify")
                step("Checking every block against the file")
                bad = [lo for lo, hi in candidate_blocks(allow_boot)
                       if loader.crc(lo, hi - lo) != fl.crc32(image[lo:hi])]
                if bad:
                    raise fl.FastLoaderError(
                        "After writing, these blocks still differ from the file: "
                        + ", ".join(f"0x{b:X}" for b in bad))
                on_status("Written and verified: the ECU matches the file.")
                if loader.resends:
                    on_status(f"({loader.resends} block(s) had to be sent again.)")
                on_state("done")
            finally:
                step("Waking the network")
                _wake_buses(conn, on_status)
    except BaseException as exc:
        if rec is not None:
            rec.close(error=exc)
        raise
    finally:
        if rec is not None:
            rec.close()
    return result


def loader_available():
    return os.path.exists(fl.IMAGE_PATH)
