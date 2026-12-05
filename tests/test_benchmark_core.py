from __future__ import annotations

import unittest

from scripts.benchmarks.benchmark_core import summarize


class BenchmarkSummaryTests(unittest.TestCase):
    def test_summary_reports_median_and_nearest_rank_p95(self):
        result = summarize([5, 1, 3, 2, 4])
        self.assertEqual(result["count"], 5)
        self.assertEqual(result["min_ms"], 1.0)
        self.assertEqual(result["median_ms"], 3.0)
        self.assertEqual(result["mean_ms"], 3.0)
        self.assertEqual(result["p95_ms"], 5.0)
        self.assertEqual(result["max_ms"], 5.0)

    def test_summary_rejects_empty_samples(self):
        with self.assertRaisesRegex(ValueError, "at least one sample"):
            summarize([])

    def test_summary_rejects_non_finite_or_negative_samples(self):
        for samples in ([-1], [float("nan")], [float("inf")]):
            with self.subTest(samples=samples):
                with self.assertRaisesRegex(ValueError, "finite and non-negative"):
                    summarize(samples)


if __name__ == "__main__":
    unittest.main()
