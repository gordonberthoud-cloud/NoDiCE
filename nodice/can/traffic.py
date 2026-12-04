"""Record every CAN frame sent and received during a read or flash.

Each Read and Flash writes one plain-text file to
%LOCALAPPDATA%\\NoDiCE\\can-logs, e.g. ``Flash_2026-12-04_14-02-11.log``:

    # NoDiCE CAN traffic log - Flash - started 2026-12-04 14:02:11
    # time_s     dir bus  id        data
         0.000000 TX  HS   000FFFFE  7A 9C 00 02 00 00
         0.004127 RX  HS   00800021  7A 9C
         0.004200 --  step 3/6: Erasing

Status messages are written in between, so it's easy to see which step a
frame belongs to. A whole-flash read sends several frames per byte, so its
log can run to a few hundred MB: only the newest KEEP files are kept.
"""

import datetime
import os
import time

from ..paths import can_log_dir
from .channel import CanChannel

KEEP = 20
BUFFER = 1 << 20


def _prune(folder, keep):
    try:
        logs = sorted((os.path.join(folder, n) for n in os.listdir(folder) if n.endswith(".log")),
                      key=os.path.getmtime)
    except OSError:
        return
    for old in logs[:-keep] if keep else logs:
        try:
            os.remove(old)
        except OSError:
            pass


def list_logs():
    """Traffic logs, newest first: [(path, size_bytes, mtime)]."""
    folder = can_log_dir()
    try:
        names = [n for n in os.listdir(folder) if n.endswith(".log")]
    except OSError:
        return []
    out = []
    for n in names:
        p = os.path.join(folder, n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append((p, st.st_size, st.st_mtime))
    return sorted(out, key=lambda r: -r[2])


def tail(path, max_lines=3000):
    """The last `max_lines` lines of a (possibly huge) log, and whether it was cut."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        block = min(size, 256 * max_lines)
        fh.seek(size - block)
        data = fh.read().decode("utf-8", errors="replace")
    lines = data.splitlines()
    cut = block < size or len(lines) > max_lines
    if block < size and lines:
        lines = lines[1:]            # first line is probably partial
    return lines[-max_lines:], cut


class TrafficRecorder:
    """Writes frames and notes to one log file. Safe to call after close()."""

    def __init__(self, kind, folder=None, keep=KEEP):
        folder = folder or can_log_dir()
        os.makedirs(folder, exist_ok=True)
        _prune(folder, keep - 1)
        now = datetime.datetime.now()
        self.path = os.path.join(folder, f"{kind}_{now:%Y-%m-%d_%H-%M-%S}.log")
        n = 2
        while os.path.exists(self.path):
            self.path = os.path.join(folder, f"{kind}_{now:%Y-%m-%d_%H-%M-%S}_{n}.log")
            n += 1
        self._fh = open(self.path, "w", encoding="utf-8", buffering=BUFFER)
        self._t0 = time.perf_counter()
        self._fh.write(f"# NoDiCE CAN traffic log - {kind} - started {now:%Y-%m-%d %H:%M:%S}\n"
                       "# time_s     dir bus  id        data\n")

    def _t(self):
        return time.perf_counter() - self._t0

    def frame(self, direction, bus, frame):
        if self._fh is None:
            return
        data = " ".join(f"{b:02X}" for b in frame.data)
        self._fh.write(f"{self._t():13.6f} {direction}  {bus:<4} {frame.can_id:08X}  {data}\n")

    def note(self, text):
        if self._fh is None:
            return
        for line in str(text).splitlines() or [""]:
            self._fh.write(f"{self._t():13.6f} --  {line}\n")

    def close(self, error=None):
        if self._fh is None:
            return
        if error is not None:
            self.note(f"ERROR: {error}")
        self.note("log closed")
        self._fh.close()
        self._fh = None


def noting(recorder, on_status):
    """An on_status callback that also writes each message into the log."""
    if recorder is None:
        return on_status

    def both(msg):
        recorder.note(msg)
        on_status(msg)
    return both


class RecordingChannel(CanChannel):
    """Passes everything to `inner` and records it."""

    def __init__(self, inner, recorder, bus="HS"):
        self._inner, self._rec, self._bus = inner, recorder, bus

    def send(self, frame, timeout_ms=200):
        self._rec.frame("TX", self._bus, frame)
        try:
            self._inner.send(frame, timeout_ms)
        except Exception as exc:
            self._rec.note(f"send failed: {exc}")
            raise

    def receive(self, max_frames=16, timeout_ms=100):
        frames = self._inner.receive(max_frames, timeout_ms)
        for f in frames:
            self._rec.frame("RX", self._bus, f)
        return frames

    def clear_rx(self):
        self._inner.clear_rx()

    def clear_tx(self):
        self._inner.clear_tx()
