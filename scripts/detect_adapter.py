"""Phase 0 -- can No-DiCE see your J2534 adapter?

What it does (all harmless):
  1. Lists every J2534 adapter installed on this Windows PC.
  2. Opens one of them and reads its firmware / driver version.

It does NOT connect to any car bus and does NOT send anything. It only proves
that Python can find and talk to your adapter's driver.

Run it from the No-DiCE folder:

    python scripts\\detect_adapter.py

If you have more than one adapter and want a specific one:

    python scripts\\detect_adapter.py --device 1
"""

import argparse
import os
import sys

# Allow running this file directly ("python scripts\detect_adapter.py") by
# putting the repo root (the folder that contains "nodice") on the path.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nodice import j2534  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="Detect J2534 adapters.")
    parser.add_argument(
        "--device", type=int, default=0,
        help="which listed adapter to open (0 = first, the default)",
    )
    args = parser.parse_args()

    devices = j2534.list_installed_devices()
    if not devices:
        print("No J2534 adapters found.")
        print("- Are you on Windows?")
        print("- Is the adapter's driver software installed?")
        print("  (No-DiCE reads the list from the Windows registry.)")
        return 1

    print(f"Found {len(devices)} J2534 adapter(s):\n")
    for i, dev in enumerate(devices):
        print(f"  [{i}] {dev}")
    print()

    if args.device < 0 or args.device >= len(devices):
        print(f"--device {args.device} is out of range.")
        return 1

    chosen = devices[args.device]
    print(f"Opening [{args.device}] {chosen.name} ...")
    lib = j2534.J2534Library(chosen.function_library)
    try:
        lib.load()
        lib.open()
        try:
            fw, dll, api = lib.read_version()
            print("  Opened OK.")
            print(f"    firmware: {fw}")
            print(f"    driver:   {dll}")
            print(f"    J2534 API:{api}")
        except j2534.J2534Error as exc:
            # Some clone adapters don't implement ReadVersion; opening is the
            # real success signal.
            print(f"  Opened OK (version read not supported: {exc})")
    except j2534.J2534Error as exc:
        print(f"  Could not open this adapter: {exc}")
        return 1
    finally:
        lib.close()

    print("\nSuccess -- No-DiCE can talk to your adapter.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
