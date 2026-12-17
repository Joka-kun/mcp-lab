from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class UnittestCheckTests(unittest.TestCase):
    def run_check(self, contents=None, *, directory="tests", create=True, candidate_package=False, verbose=False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            if create:
                tests = root / directory
                tests.mkdir()
                if contents is not None:
                    (tests / "test_fixture.py").write_text(contents)
            if candidate_package:
                package = root / "src" / "mcp_lab"
                package.mkdir(parents=True)
                (package / "__init__.py").write_text("CANDIDATE_MARKER = 42\n")
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            return subprocess.run(
                [sys.executable, "-m", "mcp_lab.unittest_check", "--start-directory", directory,
                 *(["--verbose"] if verbose else [])],
                cwd=root, env=environment, capture_output=True, text=True, timeout=10,
            )

    def test_missing_directory_fails(self):
        result = self.run_check(create=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MCP_LAB_CHECK_DISCOVERY_FAILED", result.stderr)

    def test_empty_suite_fails(self):
        result = self.run_check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MCP_LAB_CHECK_NO_TESTS", result.stderr)

    def test_all_skipped_fails(self):
        result = self.run_check("import unittest\n@unittest.skip('missing dependency')\nclass Test(unittest.TestCase):\n    def test_skip(self): pass\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MCP_LAB_CHECK_ALL_SKIPPED", result.stderr)

    def test_only_expected_failure_fails(self):
        result = self.run_check(
            "import unittest\nclass Test(unittest.TestCase):\n"
            "    @unittest.expectedFailure\n"
            "    def test_known_bug(self): self.fail('known bug')\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MCP_LAB_CHECK_NO_SUCCESSFUL_TESTS", result.stderr)

    def test_expected_failure_and_skip_without_success_fail(self):
        result = self.run_check(
            "import unittest\nclass Test(unittest.TestCase):\n"
            "    @unittest.expectedFailure\n"
            "    def test_known_bug(self): self.fail('known bug')\n"
            "    @unittest.skip('optional')\n"
            "    def test_skip(self): pass\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MCP_LAB_CHECK_NO_SUCCESSFUL_TESTS", result.stderr)

    def test_expected_failure_and_success_pass(self):
        result = self.run_check(
            "import unittest\nclass Test(unittest.TestCase):\n"
            "    @unittest.expectedFailure\n"
            "    def test_known_bug(self): self.fail('known bug')\n"
            "    def test_ok(self): self.assertTrue(True)\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_nonstandard_directory_and_real_test_pass(self):
        result = self.run_check("import unittest\nclass Test(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n", directory="Test")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failure_fails(self):
        result = self.run_check("import unittest\nclass Test(unittest.TestCase):\n    def test_fail(self): self.fail('expected')\n")
        self.assertNotEqual(result.returncode, 0)

    def test_compact_output_is_default_and_verbose_is_opt_in(self):
        fixture = "import unittest\nclass Test(unittest.TestCase):\n    def test_distinctive_success_name(self): pass\n"
        compact = self.run_check(fixture)
        detailed = self.run_check(fixture, verbose=True)
        self.assertEqual(compact.returncode, 0, compact.stderr)
        self.assertEqual(detailed.returncode, 0, detailed.stderr)
        self.assertNotIn("test_distinctive_success_name", compact.stderr)
        self.assertIn("test_distinctive_success_name", detailed.stderr)
        self.assertIn("Ran 1 test", compact.stderr)
        self.assertIn("OK", compact.stderr)

    def test_compact_output_keeps_failure_name_and_traceback(self):
        result = self.run_check(
            "import unittest\nclass Test(unittest.TestCase):\n"
            "    def test_distinctive_failure_name(self): self.fail('distinctive failure')\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("test_distinctive_failure_name", result.stderr)
        self.assertIn("AssertionError: distinctive failure", result.stderr)
        self.assertIn("FAILED (failures=1)", result.stderr)

    def test_partial_skip_remains_visible(self):
        result = self.run_check("import unittest\nclass Test(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n    @unittest.skip('missing optional tool')\n    def test_skip(self): pass\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=1", result.stderr)

    def test_isolated_mode_discovers_tests_package_from_cwd(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("class HermeticStateMixin: pass\n")
            (tests / "test_fixture.py").write_text(
                "import unittest\nfrom . import HermeticStateMixin\n"
                "class Test(HermeticStateMixin, unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n"
            )
            source = Path(__file__).resolve().parents[1] / "src"
            bootstrap = (
                "import runpy, sys; "
                f"sys.path.insert(0, {str(source)!r}); "
                "runpy.run_module('mcp_lab.unittest_check', run_name='__main__')"
            )
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c", bootstrap],
                cwd=root, capture_output=True, text=True, timeout=10,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 1 test", result.stderr)

    def test_relative_import_in_packaged_suite(self):
        for directory in ("tests", "suite/nested"):
            with self.subTest(directory=directory), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                tests = root / directory
                tests.mkdir(parents=True)
                package = tests
                while package != root:
                    (package / "__init__.py").touch()
                    package = package.parent
                (tests / "helpers.py").write_text("MARKER = 42\n")
                parent_import = ""
                if tests.parent != root:
                    (tests.parent / "helpers.py").write_text("PARENT_MARKER = 43\n")
                    parent_import = "from ..helpers import PARENT_MARKER\n"
                (tests / "test_fixture.py").write_text(
                    "import unittest\nfrom .helpers import MARKER\n"
                    + parent_import
                    + "class Test(unittest.TestCase):\n"
                    "    def test_ok(self): self.assertEqual(MARKER, 42)\n"
                    + ("    def test_parent(self): self.assertEqual(PARENT_MARKER, 43)\n"
                       if parent_import else "")
                )
                source = Path(__file__).resolve().parents[1] / "src"
                environment = dict(os.environ, PYTHONPATH=str(source), PYTHONDONTWRITEBYTECODE="1")
                result = subprocess.run(
                    [sys.executable, "-m", "mcp_lab.unittest_check", "--start-directory", directory],
                    cwd=root, env=environment, capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Ran 2 tests" if parent_import else "Ran 1 test", result.stderr)

    def test_candidate_package_is_imported_from_temporary_root(self):
        result = self.run_check(
            """import unittest
import mcp_lab

class TestCandidatePackage(unittest.TestCase):
    def test_candidate_marker(self):
        self.assertEqual(mcp_lab.CANDIDATE_MARKER, 42)
""",
            candidate_package=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 1 test", result.stderr)


    def test_successful_subtest_with_partial_skip_is_not_all_skipped(self):
        result = self.run_check(
            "import unittest\nclass Test(unittest.TestCase):\n"
            "    def test_subtests(self):\n"
            "        with self.subTest(case=1): self.skipTest('optional')\n"
            "        with self.subTest(case=2): self.assertTrue(True)\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=1", result.stderr)
