"""Run the actual local CI drivers against an isolated checkout and fake tools."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "sha256:" + "a" * 64


class LocalCITests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.repo = tmp / "repo"
        self.trace = tmp / "trace"
        self.trace.touch()
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(tmp), "TRACE": str(self.trace), "IMAGE": IMAGE,
            "MCP_LAB_VENV": str(tmp), "MCP_LAB_CI_STATE_DIR": str(tmp / "ci"),
        }
        for directory in ("scripts/ci", "tests", "versions", "src"):
            (self.repo / directory).mkdir(parents=True)
        # Match the real checkout: discovery with -t . requires an importable
        # tests package for relative imports and native integration discovery.
        (self.repo / "tests/__init__.py").touch()
        for script in ("run-checks.sh", "local-cicd.sh"):
            shutil.copy(ROOT / "scripts/ci" / script, self.repo / "scripts/ci")
        for script in ("compose-update.sh", "ci/accept_upgrade.sh", "ci/smoke_beads.sh",
                       "ci/smoke_beads_bootstrap.sh", "validate_components.py", "check_public_metadata.py",
                       "ci/smoke_mcp_inventory.py", "ci/smoke_openspec.py", "ci/smoke_private_metadata.py",
                       "ci/smoke_codebase_memory.py"):
            (self.repo / "scripts" / script).touch()
        (self.repo / ".gitignore").write_text(".state/\n__pycache__/\n")
        (self.repo / "versions/components.lock.json").write_text(json.dumps([
            {"id": name, "binary": "true", "installed": True}
            for name in ("beads", "openspec", "codebase-memory")
        ]))
        (self.repo / "tests/test_probe.py").write_text(
            "import os, subprocess, unittest\nfrom pathlib import Path\nclass Probe(unittest.TestCase):\n"
            "    def test_image(self):\n"
            "        with open(os.environ['TRACE'], 'a') as log:\n"
            "            print('suite', os.environ.get('MCP_LAB_CI_WORKER_IMAGE') or '-', file=log)\n"
            "        failure = os.environ.get('FAIL')\n"
            "        root = Path(__file__).resolve().parents[1]\n"
            "        if failure == 'drift':\n"
            "            subprocess.run(['git', 'commit', '--allow-empty', '-qm', 'drift'], cwd=root, check=True)\n"
            "        elif failure == 'dirty':\n"
            "            (root / 'scripts/compose-update.sh').write_text('change\\n', encoding='utf-8')\n"
        )
        (self.repo / "tests/test_integration_beads.py").write_text(
            "import os, unittest\nclass NativeProbe(unittest.TestCase):\n"
            "    def test_native(self):\n"
            "        binary = os.environ.get('MCP_LAB_TEST_BEADS_BIN')\n"
            "        if binary:\n"
            "            with open(os.environ['TRACE'], 'a') as log:\n"
            "                print('native', binary, file=log)\n"
        )
        binaries = tmp / "bin"
        binaries.mkdir()

        def tool(name, body):
            path = binaries / name
            path.write_text("#!/bin/sh\nset -e\n" + body + "\n")
            path.chmod(0o700)

        self.env["PYTHON"] = sys.executable
        tool("python", 'exec "$PYTHON" "$@"')
        tool("uv", '[ "$*" = "lock --check" ]')
        tool("mcp-lab", '[ "$*" = "components list" ] && cat versions/components.lock.json')
        tool("docker", '''case "$1 $2" in
  "compose config")
    if [ "$3" = --format ]; then
        printf '{"services":{"mcp":{"build":{},"image":"%s"}}}' "${MCP_LAB_IMAGE:-operator:target}"
    fi ;;
  "compose build"|"build -q")
    echo "$* ${MCP_LAB_IMAGE:--} ${MCP_LAB_GIT_SHA:--}" >> "$TRACE"
    [ "$FAIL" != build ] ;;
  "image inspect") [ "$FAIL" != inspect ]; echo "$IMAGE" ;;
  "run --rm")
    case "$*" in *--network=none*"$IMAGE"*'stamp()'*)
        echo stamp >> "$TRACE"; [ "$FAIL" != stamp ] ;;
      *) exit 2 ;;
    esac ;;
  "image rm") echo "$*" >> "$TRACE" ;;
  "image tag") echo "$*" >> "$TRACE"; [ "$FAIL" != tag ] ;;
  *) exit 2 ;;
esac''')
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.sha = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env, text=True).strip()

    def invoke(self, command, *, success=True, **env):
        self.trace.write_text("")
        run = subprocess.run(["bash", "scripts/ci/local-cicd.sh", command], cwd=self.repo,
                             env={**self.env, **env}, capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode == 0, success, run.stdout + run.stderr)
        return self.trace.read_text().splitlines()

    def test_all_builds_once_and_only_tags_the_tested_image(self):
        trace = self.invoke("all")
        candidate = trace[0].split()[-2]
        self.assertRegex(candidate, rf"^mcp-lab:ci-{self.sha}-[0-9a-f]{{16}}$")
        self.assertEqual(trace, [
            f"compose build --build-arg MCP_LAB_GIT_SHA={self.sha} mcp {candidate} {self.sha}",
            "stamp", f"suite {IMAGE}", "native true", f"image tag {IMAGE} operator:target",
            f"image rm --no-prune {candidate}",
        ])
        result = json.loads((self.repo / f".state/ci-receipt-{self.sha}.json").read_text())
        self.assertEqual(result["git_sha"], self.sha)
        self.assertEqual(result["git_tree"], self.git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(result["image_id"], IMAGE)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["checks"]["docker-build"], "pass")
        self.assertEqual(result["checks"]["beads-mcp-integration"], "pass")
        self.assertEqual(result["checks"]["docker-tag"], "pass")

    def test_all_fails_closed_and_replaces_old_receipts(self):
        receipt = self.trace.with_name("receipt.json")
        for failure, check in (("build", "docker-build"), ("inspect", "qualification"),
                               ("stamp", "docker-stamp"),
                               ("tag", "docker-tag"),
                               ("drift", "qualification"), ("dirty", "qualification")):
            with self.subTest(failure):
                receipt.write_text('{"failed": 0}')
                trace = self.invoke("all", success=False, FAIL=failure, MCP_LAB_CI_RECEIPT=str(receipt))
                self.assertEqual(json.loads(receipt.read_text())["checks"][check], "fail")
                if failure != "build":
                    self.assertTrue(trace[-1].startswith("image rm --no-prune mcp-lab:ci-"))
                if failure != "tag":
                    self.assertFalse(any("image tag" in item for item in trace))

    def test_all_rejects_a_skipped_build_and_broken_second_script(self):
        self.assertEqual(self.invoke("all", success=False, MCP_LAB_CI_SKIP="docker-build"), [])
        (self.repo / "scripts/ci/accept_upgrade.sh").write_text("if then\n")
        self.git("commit", "-qam", "broken")
        self.assertEqual(self.invoke("all", success=False), [])
        sha = self.git("rev-parse", "HEAD")
        result = json.loads((self.repo / f".state/ci-receipt-{sha}.json").read_text())
        self.assertEqual(result["checks"]["accept-upgrade"], "fail")

    def test_all_rejects_dirty_input_and_invalid_receipt_before_building(self):
        self.assertEqual(self.invoke("all", success=False, MCP_LAB_CI_RECEIPT=str(self.repo)), [])
        (self.repo / "uncommitted").touch()
        self.assertEqual(self.invoke("all", success=False), [])

    def test_standard_build_stamps_sha_and_fast_checks_stay_light(self):
        trace = self.invoke("checks")
        self.assertEqual(trace, ["suite -", f"build -q --build-arg MCP_LAB_GIT_SHA={self.sha} "
                                  f"-t mcp-lab:ci-{self.sha} . - -", "native true"])
        (self.repo / "uncommitted").touch()
        self.assertEqual(self.invoke("checks-fast"), ["suite -", "native true"])
