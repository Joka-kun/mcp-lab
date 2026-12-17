"""Unit tests for the shared provider runtime helpers."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from mcp_lab import infrastructure_runtime


class BoundedFieldTests(unittest.TestCase):
    def test_trims_and_caps_to_limit(self):
        self.assertEqual(infrastructure_runtime.bounded_field("  hello  ", 10), "hello")
        self.assertEqual(infrastructure_runtime.bounded_field("abcdef", 3), "abc")

    def test_strips_control_characters(self):
        self.assertEqual(infrastructure_runtime.bounded_field("a\tb\nc", 10), "abc")

    def test_combines_cap_and_control_strip(self):
        self.assertEqual(infrastructure_runtime.bounded_field("ab\tcdef", 4), "ab cf"[0:4].replace(" ", ""))


class HostEnvironmentTests(unittest.TestCase):
    def test_is_minimal_and_pinned(self):
        with patch("pathlib.Path.home", return_value=__import__("pathlib").Path("/home/x")):
            environment = infrastructure_runtime.host_environment()
        self.assertEqual(set(environment), {"PATH", "HOME", "LC_ALL", "LANG"})
        self.assertEqual(environment["PATH"], "/usr/bin:/bin:/usr/local/bin:/sbin:/usr/sbin")
        self.assertEqual(environment["HOME"], "/home/x")
        self.assertEqual(environment["LC_ALL"], "C.UTF-8")


if __name__ == "__main__":
    unittest.main()