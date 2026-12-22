"""Tests for the Volvo UDS PIN brute-forcer (nodice.operations).

The driver is tested against a fake UDS client, so nothing here touches a car.
The fake knows one real PIN; the driver must land on exactly that PIN by trying
the Volvo seed/key for each candidate -- the same algorithm (security.volvo_uds_key)
that unlocks a real module.
"""

import pytest

from nodice import operations
from nodice.protocols import security
from nodice.protocols import uds as uds_proto
from nodice.platforms import registry


class FakeUdsClient:
    """A stand-in UDS module: it accepts exactly `real_pin`. It re-seeds each
    request, counts wrong keys, and (optionally) locks out after `lock_after`
    wrong tries until `reset()` is called -- like a real security-access ECU."""

    def __init__(self, real_pin, seed=b"\x11\x22\x33", lock_after=None):
        self.real_pin = real_pin
        self.seed = bytes(seed)
        self.lock_after = lock_after
        self.wrong = 0
        self.locked = False
        self.reset_calls = 0
        self.seeds_given = 0

    def request_seed(self, level=0x01):
        self.seeds_given += 1
        return self.seed

    def send_key(self, level_send, key):
        if self.locked:
            raise uds_proto.UdsError(0x27, 0x37)   # requiredTimeDelayNotExpired
        want = security.volvo_uds_key(security.pin_to_bytes(self.real_pin), self.seed)
        if bytes(key) == want:
            return b"\x67" + bytes([level_send])
        self.wrong += 1
        if self.lock_after is not None and self.wrong >= self.lock_after:
            self.locked = True
        raise uds_proto.UdsError(0x27, 0x35)       # invalidKey

    # used by the lockout recovery in the hardware wrapper, not the pure driver
    def ecu_reset(self, reset_type=0x01):
        self.reset_calls += 1
        self.locked = False
        self.wrong = 0
        return b"\x51"

    def session(self, t=0x03):
        return b"\x50"


def test_finds_pin_in_range():
    client = FakeUdsClient(real_pin=0x25)
    res = operations.brute_force_volvo_pin(client, start=0x20, end=0x30)
    assert res["found"] == 0x25
    assert not res["stopped"] and not res["locked"]
    assert res["tried"] == 0x25 - 0x20 + 1


def test_not_found_when_pin_outside_range():
    client = FakeUdsClient(real_pin=0x99)
    res = operations.brute_force_volvo_pin(client, start=0x00, end=0x10)
    assert res["found"] is None
    assert res["tried"] == 0x11


def test_stop_flag_halts_search():
    client = FakeUdsClient(real_pin=0xFFFF)   # never reached
    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return calls["n"] > 5

    res = operations.brute_force_volvo_pin(client, start=0, end=0xFFFF, should_stop=should_stop)
    assert res["found"] is None
    assert res["stopped"] is True
    assert res["tried"] < 0xFFFF


def test_all_zero_seed_means_already_open():
    client = FakeUdsClient(real_pin=0x01, seed=b"\x00\x00\x00")
    res = operations.brute_force_volvo_pin(client, start=0, end=5)
    assert res["already_open"] is True
    assert res["found"] is None


def test_lockout_without_recovery_stops():
    client = FakeUdsClient(real_pin=0x50, lock_after=3)
    res = operations.brute_force_volvo_pin(client, start=0x00, end=0x80)
    # Hits the lock after 3 wrong keys and, with no recovery, reports locked.
    assert res["locked"] is True
    assert res["found"] is None


def test_lockout_recovery_lets_it_continue_and_find():
    client = FakeUdsClient(real_pin=0x50, lock_after=3)

    def recover():
        client.ecu_reset()
        return True

    res = operations.brute_force_volvo_pin(client, start=0x00, end=0x80, on_lockout=recover)
    assert res["found"] == 0x50
    assert client.reset_calls >= 1


def test_unexpected_nrc_is_raised():
    class Weird(FakeUdsClient):
        def send_key(self, level_send, key):
            raise uds_proto.UdsError(0x27, 0x11)   # serviceNotSupported, not a wrong-key code

    with pytest.raises(uds_proto.UdsError):
        operations.brute_force_volvo_pin(Weird(real_pin=0x01), start=0, end=5)


def test_wrapper_rejects_non_volvo_uds_platform():
    # Ford/Haval UDS and VAG use different key maths; the wrapper refuses them.
    for plat in ("P1", "Ford_UDS", "VAG"):
        assert not registry.pin_crackable(plat)
        with pytest.raises(ValueError):
            operations.crack_volvo_uds_pin(device=None, platform=plat, ecu_addr=0x50)
