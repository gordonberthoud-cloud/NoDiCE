"""Passive CAN sniffer -- the safe first on-car step.

What it does:
  * Opens your adapter and connects to the car's CAN bus (P1 settings:
    29-bit, 500 kbit/s).
  * LISTENS ONLY. It installs a "let everything through" filter and prints
    every CAN frame it hears. It never sends a single byte to the car.

Why first: listening cannot change or harm anything on the car, and it tells
us two things at once -- (1) that the adapter and bus settings are right (we
see real traffic), and (2) what your ECU actually puts on the wire, which is
exactly what we need to get reading right (reading was broken in the old tool
for P1).

Run it with the car's ignition on, adapter plugged in, from the No-DiCE folder:

    python scripts\\sniff_can.py                 (listen for 15 seconds)
    python scripts\\sniff_can.py --seconds 30
    python scripts\\sniff_can.py --save mycar.csv   (also save to a CSV file)

This is receive-only and safe to run on your own car.
"""

import argparse
import csv
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nodice import j2534            # noqa: E402
from nodice.platforms import p1     # noqa: E402
from nodice.protocols import d2     # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="Passive (listen-only) CAN sniffer.")
    parser.add_argument("--device", type=int, default=0, help="which adapter (0 = first)")
    parser.add_argument("--seconds", type=float, default=15.0, help="how long to listen")
    parser.add_argument("--save", metavar="FILE.csv", help="also write every frame to a CSV")
    parser.add_argument(
        "--decode-d2", action="store_true",
        help="also try to reassemble D2 messages (UNVERIFIED -- for inspection only)",
    )
    args = parser.parse_args()

    devices = j2534.list_installed_devices()
    if not devices:
        print("No J2534 adapters found. Run detect_adapter.py first.")
        return 1
    if args.device >= len(devices):
        print(f"--device {args.device} is out of range (found {len(devices)}).")
        return 1

    chosen = devices[args.device]
    print(f"Using adapter: {chosen.name}")
    print(f"Listening for {args.seconds:g} seconds (receive-only, nothing is sent)...\n")

    writer = None
    csv_file = None
    if args.save:
        csv_file = open(args.save, "w", newline="")
        writer = csv.writer(csv_file)
        writer.writerow(["time_s", "can_id_hex", "data_hex"])

    lib = j2534.J2534Library(chosen.function_library)
    channel = None
    total = 0
    collected = []
    try:
        lib.load()
        lib.open()
        channel, can = p1.open_d2_channel(lib, pass_all=True)

        start = time.time()
        while time.time() - start < args.seconds:
            frames = can.receive(max_frames=32, timeout_ms=200)
            now = time.time() - start
            for frame in frames:
                total += 1
                if args.decode_d2:
                    collected.append(frame)
                data_hex = " ".join(f"{b:02X}" for b in frame.data)
                print(f"  {now:7.3f}s  id=0x{frame.can_id:X}  {data_hex}")
                if writer:
                    writer.writerow([f"{now:.3f}", f"{frame.can_id:X}", data_hex])
    except j2534.J2534Error as exc:
        print(f"\nAdapter/bus error: {exc}")
        print("If you saw no frames at all, the ECM may be on the adapter's")
        print("other CAN channel (dual-CAN) -- note this and we'll adjust.")
        return 1
    finally:
        if channel is not None:
            channel.disconnect()
        lib.close()
        if csv_file is not None:
            csv_file.close()

    print(f"\nDone. Heard {total} frame(s).")
    if total == 0:
        print("Heard nothing. Possible reasons to note for debugging:")
        print("  * ignition off, or adapter not seated in the OBD port")
        print("  * the ECM is on the adapter's OTHER CAN channel (dual-CAN)")
        print("  * wrong bus speed for this car")
    if args.save:
        print(f"Saved to {args.save}")

    if args.decode_d2 and collected:
        responses = d2.decode_response(collected)
        print(f"\n(D2 reassembly attempt -- UNVERIFIED) {len(responses)} message(s):")
        for r in responses:
            print(f"  {r.hex()}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
