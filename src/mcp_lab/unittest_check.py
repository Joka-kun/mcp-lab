"""Operator-selectable unittest runner: an empty or skipped suite is not proof."""
from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path


class ExecutedTestResult(unittest.TextTestResult):
    """Distinguish a real success (including a subtest) from skips and xfails."""

    executed = False

    def addSuccess(self, test):
        self.executed = True
        super().addSuccess(test)

    def addSubTest(self, test, subtest, err):
        if err is None:
            self.executed = True
        super().addSubTest(test, subtest, err)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-directory", default="tests")
    parser.add_argument("--verbose", action="store_true", help="show each test name")
    args = parser.parse_args(argv)
    sys.path.insert(0, "src")
    sys.path.insert(1, str(Path.cwd()))
    try:
        # Package suites need qualified test module names for relative imports.
        # Keep standalone directories supported for user-selected fixtures.
        start = Path(args.start_directory).resolve()
        top_level = start
        while (top_level / "__init__.py").is_file() and top_level.parent != top_level:
            top_level = top_level.parent
        suite = unittest.defaultTestLoader.discover(
            args.start_directory,
            top_level_dir=str(top_level) if top_level != start else None,
        )
    except (ImportError, OSError, ValueError):
        print("MCP_LAB_CHECK_DISCOVERY_FAILED", file=sys.stderr)
        return 1
    if not suite.countTestCases():
        print("MCP_LAB_CHECK_NO_TESTS", file=sys.stderr)
        return 1
    result = unittest.TextTestRunner(
        verbosity=2 if args.verbose else 1, resultclass=ExecutedTestResult,
    ).run(suite)
    if not result.wasSuccessful():
        return 1
    if not result.executed:
        if result.expectedFailures:
            print("MCP_LAB_CHECK_NO_SUCCESSFUL_TESTS", file=sys.stderr)
        else:
            print("MCP_LAB_CHECK_ALL_SKIPPED", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Let the src-path candidate package replace any preloaded installed parent.
    sys.modules.pop("mcp_lab", None)
    raise SystemExit(main())
