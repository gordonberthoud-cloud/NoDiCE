"""Adapter timestamp-quality probe: verdicts from captured timestamps."""

import unittest

from nodice import timing_probe as tp


def _stream(period_us, jitter_seq, step_us=1, ref_id=0x100, noise_ids=(0x7E8, 0x200)):
    """Build a (can_id, timestamp_us) stream: a steady reference frame at
    `ref_id` every `period_us` (perturbed by jitter_seq, quantised to step_us),
    with a few other IDs sprinkled in so the reference is still the most common."""
    samples = []
    t = 1000
    for i, j in enumerate(jitter_seq):
        t += period_us + j
        tq = (t // step_us) * step_us
        samples.append((ref_id, tq))
        if i % 3 == 0:
            samples.append((noise_ids[i % len(noise_ids)], tq + step_us))
    return samples


class SummarizeTests(unittest.TestCase):
    def test_too_few_frames(self):
        res = tp.summarize([(0x100, i) for i in range(10)])
        self.assertEqual(res["verdict"], "too_few")

    def test_fine_grained_is_promising(self):
        # 1 us step, modest jitter -> promising.
        jit = [(-3, 2, -1, 4, 0, -2, 3, 1)[i % 8] for i in range(120)]
        res = tp.summarize(_stream(10000, jit, step_us=1))
        self.assertEqual(res["verdict"], "promising")
        self.assertEqual(res["step_us"], 1)
        self.assertEqual(res["ref_id"], 0x100)
        self.assertAlmostEqual(res["period_us"], 10000, delta=50)

    def test_coarse_millisecond_stamps_are_no_go(self):
        # Adapter stamps only every 1000 us -> gcd of gaps is >= 1000.
        jit = [(-2000, 1000, 0, 2000, -1000)[i % 5] for i in range(120)]
        res = tp.summarize(_stream(20000, jit, step_us=1000))
        self.assertEqual(res["verdict"], "no_go")
        self.assertGreaterEqual(res["step_us"], 1000)

    def test_tens_of_microseconds_is_marginal(self):
        jit = [(-40, 40, 0, 80, -80, 20)[i % 6] for i in range(120)]
        res = tp.summarize(_stream(15000, jit, step_us=40))
        self.assertEqual(res["verdict"], "marginal")

    def test_wrap_around_gap_is_ignored(self):
        # Inject a 32-bit microsecond counter wrap; it must not break stats.
        samples = _stream(10000, [0] * 120, step_us=1)
        samples = samples[:60] + [(0x100, 5)] + samples[60:]  # a backwards jump
        res = tp.summarize(samples)
        self.assertIn(res["verdict"], ("promising", "marginal"))
        self.assertGreater(res["frames"], 100)


if __name__ == "__main__":
    unittest.main()
