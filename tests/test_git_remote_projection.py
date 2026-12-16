"""Credential-free remote display through the real MCP STDIO entry point."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_lab import project_git
from mcp_lab._process import ProcessResult
from mcp_lab.state import register_workspace
from tests import HermeticStateMixin

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ((), ("--read-only",), ("--project-management",))
TOOLS = ("project_git_remotes", "project_git_inspect")


class RemoteDisplayPolicyTests(unittest.TestCase):
    def test_supported_display_policy(self):
        private = uuid.uuid4().hex
        expected = (
            (f"git+ssh://{private}@host.invalid:22/repo@v1.git#{private}", "git+ssh://host.invalid:22/repo@v1.git"),
            (f"{private}@[2001:db8::1]:repo.git", "[2001:db8::1]:repo.git"),
            (f"file:///tmp/checkout%20folder/repo.git?key={private}", "file:///tmp/checkout%20folder/repo.git"),
            ("../ordinary workspace/repo.git", "../ordinary workspace/repo.git"),
            ("repos/repo.git", "repos/repo.git"),
        )
        for raw, display in expected:
            self.assertTrue(project_git._redact_url(raw) == display, "supported display was not preserved")
        for raw in (
            "", f"helper::{private}", f"unknown://{private}@host.invalid/repo.git",
            f"https://{private}@@host.invalid", "https://[::1", "https://host.invalid:65536",
            f"https://host.invalid/repo.git\n{private}", f"https://host.invalid\\{private}",
            f"//{private}@host.invalid/repo.git", f"ssh://[{private}]:22", f"ssh://:{private}@",
        ):
            self.assertTrue(project_git._redact_url(raw) == project_git._REDACTED_REMOTE,
                            "unsupported or malformed URL escaped redaction")

    def test_many_unambiguous_remotes_cost_one_config_read(self):
        data = "".join(f"remote.origin{index:02}.url\nhttps://public.invalid/{index}\0" for index in range(32))
        data += "url.https://elsewhere.invalid/.pushinsteadof\nunrelated:\0"
        with patch.object(project_git, "_git", return_value=ProcessResult(0, data, "")) as git:
            projected = project_git._list_remotes(Path("/unused"))
        self.assertEqual(len(projected), 32)
        git.assert_called_once()

    def test_rewrite_fallback_is_bounded_and_never_uses_stderr(self):
        data = "".join(f"remote.origin{index:03}.url\nfixture:{index}\0" for index in range(100))
        data += "url.https://public.invalid/.insteadof\nfixture:\0"
        private = uuid.uuid4().hex
        def git(_root, command, *args, **kwargs):
            if command == "config":
                return ProcessResult(0, data, "")
            return ProcessResult(128, private, private)
        with patch.object(project_git, "_git", side_effect=git) as calls:
            projected = project_git._list_remotes(Path("/unused"))
        self.assertEqual(len(projected), project_git._MAX_DISPLAY_REMOTES)
        self.assertLessEqual(calls.call_count, 1 + project_git._MAX_EFFECTIVE_LOOKUPS)
        self.assertTrue(all(
            item["fetch_url"] == item["push_url"] == project_git._REDACTED_REMOTE for item in projected
        ))


class RemoteProjectionTests(HermeticStateMixin, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def git(self, root, *args):
        result = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, timeout=5,
            env=dict(os.environ) | {
                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
            },
        )
        # Never put synthetic credential sentinels in test diagnostics.
        self.assertEqual(result.returncode, 0, f"fixture Git {args[0]} failed")
        return result.stdout

    def workspace(self, name):
        root = self.directory / name
        root.mkdir()
        self.git(root, "init", "-q")
        (root / "fixture").write_text("unchanged", encoding="utf-8")
        self.git(root, "add", "fixture")
        self.git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Synthetic checkout")
        return register_workspace(name, root).id, root

    async def test_real_stdio_profiles_return_only_safe_effective_remote_projections(self):
        workspace, root = self.workspace("remote-fixture")
        empty, _ = self.workspace("no-remotes")
        self.git(root, "remote", "add", "local", "./ordinary local/repo.git")
        self.git(root, "remote", "add", "plain", "https://public.invalid/owner/repo.git")
        self.git(root, "remote", "add", "ipv6", "ssh://[2001:db8::1]:2200/owner/repo.git")
        self.git(root, "remote", "add", "second-fetch", "https://primary.invalid/first.git")
        self.git(root, "config", "--add", "remote.second-fetch.url", "https://secondary.invalid/second.git")
        user, query, fragment, password, rewrite, opaque, multiline = tuple(uuid.uuid4().hex for _ in range(7))
        self.git(root, "remote", "add", "scp", f"{user}@ssh.invalid:owner/repo.git")
        self.git(root, "remote", "set-url", "--push", "scp",
                 f"ssh://{user}:{password}@push.invalid:2201/owner/repo.git")
        self.git(root, "remote", "add", "direct",
                 f"https://{user}:{password}@public.invalid/direct.git?access_token={query}&other=argument#{fragment}")
        self.git(root, "remote", "add", "rewritten", f"fixture:repo.git?arbitrary={rewrite}#ignored")
        self.git(root, "config", "--add",
                 f"url.https://{user}:{password}@rewrite.invalid/team/.insteadOf", "fixture:")
        self.git(root, "config", "--add",
                 f"url.ssh://{user}@push-rewrite.invalid/team/.pushInsteadOf", "fixture:")
        self.git(root, "config", "--add", "remote.unsupported.url", f"helper::{opaque}")
        self.git(root, "config", "--add", "remote.malformed.url", f"https://not.valid/repo.git\n{multiline}")
        before = (root / ".git" / "config").read_bytes()
        expected = {
            "direct": ("https://public.invalid/direct.git", "https://public.invalid/direct.git"),
            "ipv6": ("ssh://[2001:db8::1]:2200/owner/repo.git", "ssh://[2001:db8::1]:2200/owner/repo.git"),
            "local": ("./ordinary local/repo.git", "./ordinary local/repo.git"),
            "malformed": ("[redacted remote URL]", "[redacted remote URL]"),
            "plain": ("https://public.invalid/owner/repo.git", "https://public.invalid/owner/repo.git"),
            "rewritten": ("https://rewrite.invalid/team/repo.git", "ssh://push-rewrite.invalid/team/repo.git"),
            "scp": ("ssh.invalid:owner/repo.git", "ssh://push.invalid:2201/owner/repo.git"),
            "second-fetch": ("https://primary.invalid/first.git", "https://primary.invalid/first.git"),
            "unsupported": ("[redacted remote URL]", "[redacted remote URL]"),
        }
        definitions = []
        for flags in PROFILES:
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "mcp_lab.cli", "server", "run", *flags],
                env=dict(os.environ) | {"PYTHONPATH": str(ROOT / "src")},
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as mcp:
                    await mcp.initialize()
                    definitions.append([tool.model_dump() for tool in (await mcp.list_tools()).tools])
                    for tool in TOOLS:
                        with self.subTest(profile=flags, tool=tool):
                            result = await mcp.call_tool(tool, {"workspace_id": workspace})
                            self.assertFalse(result.is_error, "remote projection unexpectedly failed")
                            output = result.model_dump_json()
                            leaks = [field for field, value in (
                                ("userinfo", user), ("query", query), ("fragment", fragment),
                                ("password", password), ("rewrite", rewrite), ("helper", opaque),
                                ("multiline", multiline),
                            ) if value in output]
                            self.assertEqual(leaks, [], "synthetic credentials reached the MCP response")
                            actual = {
                                item["name"]: (item.get("fetch_url"), item.get("push_url"))
                                for item in result.structured_content["remotes"]
                            }
                            self.assertEqual(actual, expected)
                            result = await mcp.call_tool(tool, {"workspace_id": empty})
                            self.assertFalse(result.is_error, "empty remote projection unexpectedly failed")
                            self.assertEqual(result.structured_content["remotes"], [])
        self.assertEqual(len(definitions[0]), 89)
        self.assertEqual(definitions[1:], [definitions[0], definitions[0]])
        self.assertTrue((root / ".git" / "config").read_bytes() == before, "Git config changed")
