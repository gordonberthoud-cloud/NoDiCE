"""Security-access key derivation tests.

The SA2 cases are the old VolvoTools' own documented test vectors (program +
seed -> key pairs from its SA2 research file). If our clean reimplementation
produces the same keys, the emulation is correct. Nothing here touches a car.
"""

import pytest

from nodice.protocols import security


# (program bytes, [(seed, expected_key), ...]) from the old tool's SA2.cpp.
SA2_CASES = [
    ([0x93, 0x00, 0x00, 0x37, 0x19, 0x4C],
     [(0xFAF0FE11, 0xFAF1352A), (0x06060607, 0x06063D20)]),
    ([0x68, 0x05, 0x81, 0x4A, 0x05, 0x87, 0x5F, 0xBD, 0x5D, 0xBD, 0x49, 0x4C],
     [(0x0CF4233D, 0xC1393A1C), (0x10667401, 0xB3B43B58)]),
    ([0x68, 0x03, 0x81, 0x93, 0x54, 0x41, 0x4A, 0x49, 0x4A, 0x05, 0x87, 0x53,
      0x41, 0x4A, 0x49, 0x49, 0x4C],
     [(0x06060607, 0xE376C3C5), (0xE929EA29, 0x7ED3F7F4),
      (0x0A0B0C0D, 0x10E29E9C), (0xABCDEF00, 0xAC388006)]),
    ([0x68, 0x03, 0x87, 0x00, 0x3F, 0x17, 0x35, 0x93, 0xA3, 0xFF, 0x78, 0x90,
      0x4A, 0x01, 0x82, 0x49, 0x4C],
     [(0x06060607, 0x259E0AC3), (0xFAF0FE11, 0x4BB357ED)]),
    ([0x68, 0x05, 0x93, 0x02, 0xE1, 0x42, 0x3A, 0x81, 0x81, 0x87, 0x34, 0x61,
      0x12, 0x00, 0x81, 0x4A, 0x06, 0x82, 0x87, 0x06, 0xA3, 0xF2, 0x03, 0x87,
      0x0A, 0x45, 0x64, 0x28, 0x49, 0x4C],
     [(0x830C8F83, 0xFD7748F4), (0x06060607, 0xBB78D098), (0xE929EA29, 0x2F70CD8C)]),
    ([0x68, 0x04, 0x81, 0x93, 0x7F, 0x38, 0xE7, 0x5C, 0x4A, 0x07, 0x87, 0x29,
      0x7C, 0x13, 0xA5, 0x6B, 0x05, 0x93, 0x3F, 0x9B, 0x2E, 0x4B, 0x49, 0x4C],
     [(0x01020304, 0xE2D0756D), (0x0A0B0C0D, 0x07DA4B36),
      (0xAABBCCDD, 0x675C7D2D), (0x2A2B2C2D, 0x685A8AD5)]),
    ([0x68, 0x02, 0x81, 0x49, 0x93, 0xA5, 0x5A, 0x55, 0xAA, 0x4A, 0x05, 0x87,
      0x81, 0x05, 0x95, 0x26, 0x68, 0x05, 0x82, 0x49, 0x84, 0x5A, 0xA5, 0xAA,
      0x55, 0x87, 0x03, 0xF7, 0x80, 0x6A, 0x4C],
     [(0x01020304, 0x7952E8D2), (0x0A0B0C0D, 0x983109B3),
      (0xAABBCCDD, 0xD81336E1), (0xABCDEF00, 0xFFF091A5),
      (0x11223344, 0x7F5EEEAA), (0x1A1B1C1D, 0x6A37F02E), (0x2A2B2C2D, 0x6825EA2C)]),
]


@pytest.mark.parametrize("program,vectors", SA2_CASES)
def test_sa2_matches_old_tool_vectors(program, vectors):
    for seed, expected in vectors:
        assert security.sa2_key(program, seed) == expected, f"seed {seed:08X}"


def test_sa2_key_bytes_roundtrip():
    prog = [0x93, 0x00, 0x00, 0x37, 0x19, 0x4C]
    assert security.sa2_key_bytes(prog, b"\x06\x06\x06\x07") == b"\x06\x06\x3D\x20"


def test_sa2_bad_opcode_raises():
    with pytest.raises(security.SA2Error):
        security.sa2_key([0xFF, 0x4C], 0x1234)


def test_sa2_runaway_raises():
    # BRA back to itself: never reaches READY.
    with pytest.raises(security.SA2Error):
        security.sa2_key([0x6B, 0xFE], 0)   # offset 0xFE = -2 -> loops on itself


# -- Volvo UDS seed->key -----------------------------------------------------

def test_volvo_key_is_deterministic_and_three_bytes():
    key1 = security.volvo_uds_key(b"\x12\x34\x56\x78\x9A", b"\x01\x02\x03")
    key2 = security.volvo_uds_key(b"\x12\x34\x56\x78\x9A", b"\x01\x02\x03")
    assert key1 == key2
    assert len(key1) == 3


def test_volvo_key_changes_with_seed_and_pin():
    base = security.volvo_uds_key(b"\x00\x00\x00\x00\x00", b"\x01\x02\x03")
    assert base != security.volvo_uds_key(b"\x00\x00\x00\x00\x01", b"\x01\x02\x03")
    assert base != security.volvo_uds_key(b"\x00\x00\x00\x00\x00", b"\x01\x02\x04")


def test_volvo_key_validates_lengths():
    with pytest.raises(ValueError):
        security.volvo_uds_key(b"\x00\x00\x00", b"\x01\x02\x03")


# -- VAG fixed seed->key (old tool's generateKeyCommon) ----------------------

def _ref_generate_key_common(seed):
    """Independent reimplementation of the old tool's generateKeyCommon, line
    for line from KWPProtocolCommonSteps.cpp, to check the module against."""
    s = seed & 0xFFFFFFFF
    for _ in range(5):
        if s & 0x80000000:
            s = (0x5FBD5DBD ^ (((s << 1) | (s >> 31)) & 0xFFFFFFFF)) & 0xFFFFFFFF
        else:
            s = ((s << 1) | (s >> 31)) & 0xFFFFFFFF
    return s


@pytest.mark.parametrize("seed", [
    0x00000000, 0x00000001, 0x80000000, 0xFFFFFFFF, 0x12345678,
    0xDEADBEEF, 0x0CF4233D, 0xFAF0FE11, 0xA5A5A5A5, 0x7FFFFFFF,
])
def test_vag_fixed_key_matches_old_tool(seed):
    seed_bytes = seed.to_bytes(4, "big")
    expected = _ref_generate_key_common(seed).to_bytes(4, "big")
    assert security.vag_kwp_fixed_key(seed_bytes) == expected


def test_vag_fixed_key_known_anchors():
    # Hand-computed from generateKeyCommon, as fixed checks on the reference too.
    assert security.vag_kwp_fixed_key(b"\x00\x00\x00\x01") == b"\x00\x00\x00\x20"
    assert security.vag_kwp_fixed_key(b"\x80\x00\x00\x00") == b"\x85\x20\xAD\x30"


def test_build_key_fn_vag_defaults_to_fixed_key():
    # No SA2 program: KWP/TP20 must fall back to the old tool's fixed algorithm
    # (not None), so a VAG flash unlocks the way the old tool did.
    for proto in ("tp20", "kwp"):
        fn = security.build_key_fn(proto)
        assert fn is not None
        assert fn(b"\x00\x00\x00\x01") == b"\x00\x00\x00\x20"


def test_build_key_fn_vag_prefers_sa2_when_given():
    # SA2 still wins when supplied (NoDiCE's extra capability, not downgraded).
    prog = [0x93, 0x00, 0x00, 0x37, 0x19, 0x4C]
    fn = security.build_key_fn("tp20", sa2_program=prog)
    assert fn(b"\x06\x06\x06\x07") == b"\x06\x06\x3D\x20"


def test_pin_to_bytes_forms():
    assert security.pin_to_bytes("0x123456789A") == b"\x12\x34\x56\x78\x9A"
    assert security.pin_to_bytes(0x9A) == b"\x00\x00\x00\x00\x9A"
    assert security.pin_to_bytes(b"\x01\x02\x03\x04\x05") == b"\x01\x02\x03\x04\x05"
