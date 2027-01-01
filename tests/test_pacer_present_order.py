# Copyright © Advanced Micro Devices, Inc., or its affiliates.
# SPDX-License-Identifier:  MIT

"""The pacer model's contract for present order and per-kind cadence."""

import unittest

from tests.support import load

sim = load("analysis/fsr3_1_4_pacer_sim.py")


class PresentOrder(unittest.TestCase):
    def test_early_generated_waits_and_the_real_frame_follows_the_target(self):
        # The real frame is ready 7 ms before the generated one, but the
        # presenter still shows generated first, at the 8 ms target, and
        # the real frame one spacing later.
        frames = sim.present_entry(0.0, 8.0, 6.0, 1.0)
        self.assertEqual(
            [(frame.kind, frame.present_ms) for frame in frames],
            [("generated", 8.0), ("real", 16.0)],
        )

    def test_a_late_real_frame_pushes_the_next_generated_target_out(self):
        # The real frame is not ready until 30 ms, so the next generated
        # target slides to 38 ms instead of snapping back to the 8 ms
        # cadence: the deadline chain is continuous.
        first = sim.present_entry(0.0, 8.0, 1.0, 30.0)
        self.assertEqual(first[-1].present_ms, 30.0)
        second = sim.present_entry(30.0, 8.0, 31.0, 31.0)
        self.assertEqual([frame.present_ms for frame in second], [38.0, 46.0])

    def test_a_slow_real_renderer_stretches_only_the_real_interval(self):
        # 12 ms of real GPU work at a 8 ms pacer: the generated interval
        # holds at the target while the real interval follows the work.
        result = sim.simulate(20, 12.0, 0.1, 8.0)
        self.assertAlmostEqual(result["generated_interval_p50_ms"], 8.0)
        self.assertAlmostEqual(result["real_interval_p50_ms"], 12.1)
        self.assertEqual(result["zero_or_sub_ms_intervals"], 0)


if __name__ == "__main__":
    unittest.main()
