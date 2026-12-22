import unittest

from tests.support import load

sim = load("analysis/fsr3_1_4_pacer_sim.py")

# The script's own --test cases, collected here too.
PacerTests = sim.PacerTests


class PublishedResults(unittest.TestCase):
    """The numbers docs/first-descendant.md quotes for the default inputs."""

    def test_stock(self):
        result = sim.simulate(300, 33.7, 7.2, 12.6)
        self.assertAlmostEqual(result["fps"], 37.42, places=2)
        self.assertAlmostEqual(result["p50_ms"], 12.6)
        self.assertAlmostEqual(result["p95_ms"], 40.9)
        self.assertEqual(result["zero_or_sub_ms_intervals"], 0)
        self.assertAlmostEqual(result["busy_spin_ms_per_present"], 6.3)

    def test_rejected_catch_up(self):
        result = sim.simulate(300, 33.7, 7.2, 12.6, catch_up=True)
        self.assertAlmostEqual(result["fps"], 48.98, places=2)
        self.assertAlmostEqual(result["p50_ms"], 0.0)
        self.assertAlmostEqual(result["p95_ms"], 40.9)
        self.assertEqual(result["zero_or_sub_ms_intervals"], 300)
        self.assertAlmostEqual(result["busy_spin_ms_per_present"], 0.0)


class SpinTime(unittest.TestCase):
    def test_wait_is_not_counted_twice(self):
        # Work is ready 5 ms after the previous real present and the target
        # spacing is 10 ms. The presenter spins 5 ms, then 10 ms. It cannot
        # spin for the real frame while it still waits for the generated one.
        result = sim.simulate(50, 4.0, 1.0, 10.0)
        self.assertAlmostEqual(result["busy_spin_ms_per_present"], 7.5)


class Percentile(unittest.TestCase):
    def test_order_and_ends(self):
        values = [30.0, 10.0, 20.0]
        self.assertEqual(sim.percentile(values, 0.0), 10.0)
        self.assertEqual(sim.percentile(values, 0.5), 20.0)
        self.assertEqual(sim.percentile(values, 1.0), 30.0)
        self.assertEqual(values, [30.0, 10.0, 20.0])

    def test_empty_is_a_clear_error(self):
        with self.assertRaises(ValueError):
            sim.percentile([], 0.5)


class DegenerateInput(unittest.TestCase):
    def test_too_few_pairs(self):
        for pairs in (0, 1):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                sim.simulate(pairs, 33.7, 7.2, 12.6)

    def test_no_elapsed_time(self):
        with self.assertRaises(ValueError):
            sim.simulate(5, 0.0, 0.0, 0.0)


if __name__ == "__main__":
    unittest.main()
