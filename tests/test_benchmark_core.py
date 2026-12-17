from __future__ import annotations

import asyncio
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

from scripts.benchmarks.benchmark_core import (
    _measure_command, _measure_concurrent_mcp, _mcp_sample, summarize,
)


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
        self.assertEqual(result["samples_ms"], [12.0, 13.0])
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


class SessionBenchmarkTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_sessions_overlap_and_report_all_samples(self):
        entered = 0
        all_started = asyncio.Event()

        async def sample(_parameters, *, timeout_seconds):
            nonlocal entered
            entered += 1
            if entered == 5:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), timeout=1)
            return {"initialize": 2.0, "session_total": 3.0}

        with patch("scripts.benchmarks.benchmark_core._mcp_sample", side_effect=sample):
            result = await _measure_concurrent_mcp(None, sessions=5, timeout_seconds=2)
        self.assertEqual(result["completed"], 5)
        self.assertEqual(result["sessions"], 5)
        self.assertEqual(result["latency"]["initialize"]["count"], 5)
        self.assertEqual(result["latency"]["initialize"]["p95_ms"], 2.0)
        self.assertGreater(result["sessions_per_second"], 0)

    async def test_concurrent_sessions_fail_closed(self):
        with patch("scripts.benchmarks.benchmark_core._mcp_sample",
                   side_effect=RuntimeError("MCP failed")):
            with self.assertRaises(ExceptionGroup):
                await _measure_concurrent_mcp(None, sessions=2, timeout_seconds=2)
        with self.assertRaises(ValueError):
            await _measure_concurrent_mcp(None, sessions=0, timeout_seconds=2)

    async def test_repeated_calls_reuse_session_and_preserve_short_session_metric(self):
        names = ("lab_status", "developer_components")
        client = SimpleNamespace(
            initialize=AsyncMock(),
            list_tools=AsyncMock(return_value=SimpleNamespace(
                tools=[SimpleNamespace(name=name) for name in names],
            )),
            call_tool=AsyncMock(return_value=SimpleNamespace(is_error=False)),
        )

        @asynccontextmanager
        async def streams(_parameters):
            yield None, None

        @asynccontextmanager
        async def session(_read, _write):
            yield client

        with (
            patch("scripts.benchmarks.benchmark_core.stdio_client", side_effect=streams) as transport,
            patch("scripts.benchmarks.benchmark_core.ClientSession", side_effect=session) as connection,
        ):
            result = await _mcp_sample(None, timeout_seconds=5)
        transport.assert_called_once()
        connection.assert_called_once()
        client.initialize.assert_awaited_once()
        client.list_tools.assert_awaited_once()
        self.assertEqual(client.call_tool.await_args_list, [
            call(name, arguments={}) for _ in range(6) for name in names
        ])
        self.assertEqual(set(result), {
            "initialize", "tools_list", "lab_status_call", "developer_components_call",
            "session_total", "lab_status_reused_call_median", "developer_components_reused_call_median",
        })
        self.assertTrue(all(value >= 0 for value in result.values()))


if __name__ == "__main__":
    unittest.main()
