"""Dashboard clock: sent after a pause, a few times, and a plain message when the MS bus isn't open."""

import time

from nodice import operations


class _Bus:
    def __init__(self):
        self.sent = []

    def send_many(self, frames):
        self.sent.append(list(frames))


class _Conn:
    def __init__(self, ms=None, ms_error=None):
        self.ms, self.ms_error = ms, ms_error


def test_clock_sent_repeatedly_after_settle(monkeypatch):
    sleeps = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    bus, msgs = _Bus(), []
    assert operations.set_dim_clock(_Conn(bus), msgs.append)
    assert len(bus.sent) == operations.CLOCK_REPEATS
    assert sleeps[0] == operations.CLOCK_SETTLE_S
    assert msgs[-1].startswith("Set the dashboard clock to")


def test_no_ms_bus_says_why(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    msgs = []
    assert not operations.set_dim_clock(_Conn(None, "HS is already using pins 3+11"), msgs.append)
    assert "3 + 11" in msgs[0]
