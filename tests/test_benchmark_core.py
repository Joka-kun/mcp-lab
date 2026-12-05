from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.benchmarks.benchmark_core import _measure_command, summarize


class BenchmarkSummaryTests(unittest.TestCase):
    def test_summary_reports_median_and_nearest_rank_p95(self):
        result = summarize([5, 1, 3, 2, 4])
        self.assertEqual(result["count"], 5)
        self.assertEqual(result["min_ms"], 1.0)
        self.assertEqual(result["median_ms"], 3.0)
        self.assertEqual(result["mean_ms"], 3.0)
        self.assertEqual(result["p95_ms"], 5.0)
        self.assertEqual(result["max_ms"], 5.0)

    def test_measure_command_separates_first_run_warmup_and_samples(self):
        with patch(
            "scripts.benchmarks.benchmark_core._run_command",
            side_effect=[10.0, 11.0, 12.0, 13.0],
        ) as run:
            result = _measure_command(
                ["python", "-c", "pass"],
                root=Path("."),
                environment={},
                iterations=2,
                warmups=1,
            )
        self.assertEqual(result["first_process_run_ms"], 10.0)
        self.assertEqual(result["steady_state"]["samples_ms"], [12.0, 13.0])
        self.assertEqual(result["steady_state"]["count"], 2)
        self.assertEqual(run.call_count, 4)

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
