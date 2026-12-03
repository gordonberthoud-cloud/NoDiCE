"""High-level operations the UI (and scripts) call.

This is the single place the actual adapter work lives, so the graphical app
and the fallback scripts behave identically. Nothing here knows about tkinter
or about printing -- callers pass in small callbacks for output and status, so
the same functions drive a window or a terminal.

Everything here is read-only / listen-only on the car.
"""

import time

from . import j2534
from .platforms import p1


def detect_adapters():
    """Return the list of installed J2534 adapters (possibly empty)."""
    return j2534.list_installed_devices()


def identify_adapter(device):
    """Open one adapter and read its version. Returns a dict of details.

    Opening the adapter does not touch any car bus. Raises j2534.J2534Error
    if the adapter can't be opened.
    """
    lib = j2534.J2534Library(device.function_library)
    lib.load()
    lib.open()
    try:
        info = {"opened": True, "firmware": None, "driver": None, "api": None}
        try:
            fw, dll, api = lib.read_version()
            info.update(firmware=fw, driver=dll, api=api)
        except j2534.J2534Error:
            # Some clones don't implement ReadVersion; opening is the real
            # success signal.
            pass
        return info
    finally:
        lib.close()


class CaptureSession:
    """A listen-only CAN capture that can be started and stopped.

    Usage:
        session = CaptureSession(device)
        session.run(on_frame=..., on_status=..., should_stop=..., seconds=30)

    `run` blocks, so callers put it on a background thread. `on_frame` gets
    (elapsed_seconds, can_id, data_bytes) for each frame; `on_status` gets
    short human messages; `should_stop` is a zero-arg callable that returns
    True to stop early. `seconds=None` means "until should_stop()".

    Captured frames are also kept in `self.frames` for saving afterwards.
    """

    def __init__(self, device):
        self.device = device
        self.frames = []  # list of (elapsed, can_id, data_bytes)

    def run(self, on_frame=None, on_status=None, should_stop=None, seconds=30.0):
        on_frame = on_frame or (lambda *a: None)
        on_status = on_status or (lambda *a: None)
        should_stop = should_stop or (lambda: False)

        self.frames = []
        lib = j2534.J2534Library(self.device.function_library)
        channel = None
        try:
            on_status("Loading adapter driver...")
            lib.load()
            lib.open()
            on_status("Connecting to the car bus (listen-only)...")
            channel, can = p1.open_d2_channel(lib, pass_all=True)
            on_status("Listening. Nothing is being sent to the car.")

            start = time.time()
            while True:
                if should_stop():
                    on_status("Stopped.")
                    break
                if seconds is not None and (time.time() - start) >= seconds:
                    on_status("Finished (time limit reached).")
                    break
                frames = can.receive(max_frames=32, timeout_ms=200)
                elapsed = time.time() - start
                for frame in frames:
                    self.frames.append((elapsed, frame.can_id, frame.data))
                    on_frame(elapsed, frame.can_id, frame.data)
        finally:
            if channel is not None:
                channel.disconnect()
            lib.close()
        return self.frames

    def save_csv(self, path):
        """Write captured frames to a CSV file. Returns the frame count."""
        import csv

        with open(path, "w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["time_s", "can_id_hex", "data_hex"])
            for elapsed, can_id, data in self.frames:
                data_hex = " ".join(f"{b:02X}" for b in data)
                writer.writerow([f"{elapsed:.3f}", f"{can_id:X}", data_hex])
        return len(self.frames)
