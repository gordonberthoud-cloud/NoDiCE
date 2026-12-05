"""Adapter timestamp-quality probe for the CEM timing crack.

The CEM PIN crack is a timing side-channel: it tells a correct PIN byte from a
wrong one by how long the module takes to answer, so it lives or dies on how
precisely we can measure time. On a dedicated board that is a nanosecond
hardware clock wired to the CAN controller. Through a J2534 USB adapter the
only timing we get is the microsecond timestamp the adapter stamps on each
received frame. This module turns a passive capture of those timestamps into
plain numbers that say whether the adapter is fine-grained and steady enough to
be worth attempting the crack.

Pure functions, no hardware -- unit-tested in tests/test_timing_probe.py. The
capture itself lives in operations.timing_steadiness_test (it needs the
adapter); it is passive (listen only), so nothing is sent to any module.
"""

from collections import Counter
from functools import reduce
from math import gcd
from statistics import median, pstdev

MIN_FRAMES = 50          # too few below this to say anything
MIN_REF_GAPS = 20        # gaps needed from the reference frame


def _positive_gaps(ts_list):
    """Consecutive timestamp differences, dropping zero/negative (a 32-bit
    microsecond counter wraps about every 71 minutes; a wrap shows as one
    negative gap, which we simply skip)."""
    return [b - a for a, b in zip(ts_list, ts_list[1:]) if b - a > 0]


def summarize(samples):
    """samples: list of (can_id, timestamp_us) in the order they arrived.

    Returns a dict of numbers plus a `verdict` and a plain-language `message`.
    Verdicts: "too_few", "no_go", "marginal", "promising".
    """
    result = {"frames": len(samples)}
    if len(samples) < MIN_FRAMES:
        result.update(verdict="too_few",
                      message="Not enough frames arrived. Is the ignition on and the "
                              "adapter on the right CAN pins?")
        return result

    # The most frequent arbitration ID is our steady reference frame.
    counts = Counter(can_id for can_id, _ in samples)
    ref_id, ref_count = counts.most_common(1)[0]
    ref_ts = [ts for can_id, ts in samples if can_id == ref_id]
    gaps = _positive_gaps(ref_ts)
    if len(gaps) < MIN_REF_GAPS:
        result.update(verdict="too_few",
                      message="No frame repeated often enough to measure. Let it run longer.")
        return result

    med = median(gaps)
    # Timestamp step: the greatest common divisor of the gaps. If the adapter
    # stamps every microsecond, varied gaps give a gcd of 1; if it only stamps
    # in, say, 1000 us jumps, every gap is a multiple of 1000 and the gcd shows
    # it. This is the clean read on the adapter's own resolution.
    step = reduce(gcd, gaps)
    # Spacing jitter: how much the gap between reference frames wobbles. This
    # includes the sending module's own scheduling jitter, so it is an upper
    # bound on the adapter's contribution, not the adapter alone. One outlier
    # (e.g. a dropped frame) is trimmed so it doesn't dominate.
    core = [g for g in gaps if g < 5 * med] or gaps
    jitter = pstdev(core) if len(core) > 1 else 0.0

    result.update(ref_id=ref_id, ref_count=ref_count,
                  period_us=med, step_us=step, jitter_us=jitter)
    result.update(_verdict(step, jitter))
    return result


def _verdict(step_us, jitter_us):
    """Judge mainly on the timestamp step (the clean adapter signal). Jitter is
    reported for context but is not the deciding factor, because most of it is
    the sending module's jitter, and the real crack measures its own
    request/response round-trips, not passive spacing."""
    if step_us > 200:
        return {"verdict": "no_go",
                "message": "The adapter only timestamps in steps of about "
                           f"{step_us} us -- far too coarse to see the timing "
                           "signal. A Mongoose-only CEM crack will not work; a "
                           "dedicated board is the route."}
    if step_us > 20:
        return {"verdict": "marginal",
                "message": f"Timestamps step in about {step_us} us -- coarse. A "
                           "crack might work with very heavy averaging, but it is "
                           "a long shot."}
    return {"verdict": "promising",
            "message": f"Timestamps are fine-grained (about {step_us} us step). "
                       "That clears the first hurdle, so the crack is worth "
                       "attempting. Next step is an active request/response "
                       "timing run to measure the real noise floor."}
