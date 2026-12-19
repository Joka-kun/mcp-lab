"""Exercise the guarded preflight without a Docker daemon."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class ComposeUpdatePreflightTest(unittest.TestCase):
    def test_prepared_image_checks_live_broker_before_tagging(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "compose-update.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            shutil.copy(script, root / "scripts" / script.name)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "scripts"], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Test",
                            "-c", "user.email=test@example.invalid", "commit", "-qm", "test"], check=True)
            head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            (root / ".git/info/exclude").write_text(".compose-update.lock\n")
            bindir = root / ".git" / "bin"
            bindir.mkdir()
            docker = bindir / "docker"
            docker.write_text("""#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
with open(os.environ['TEST_LOG'], 'a') as f:
    f.write(' '.join(a) + '\\n')
if a[0] == 'compose':
    a = a[3:]
    if a[0] == 'config':
        if '--services' in a: print('mcp\\nbroker')
    elif a[0] == 'ps': print(a[-1] + '-container')
    elif a[0] == 'run':
        assert os.environ['MCP_LAB_IMAGE'] == 'sha256:' + 'b' * 64
        print('{"broker_capacity":{"status":"ok","current":{"workers":' + os.environ['WORKERS'] + '}}}')
    else: sys.exit(3)
elif a[0] == 'image': print('sha256:' + 'b' * 64)
elif a[0] == 'inspect':
    print('healthy' if 'Health.Status' in a[2] else 'sha256:' + 'a' * 64)
elif a[0] == 'tag': sys.exit(42)
else: sys.exit(4)
""")
            docker.chmod(0o755)
            for workers, expect_tag in [("0", True), ("1", False)]:
                with self.subTest(workers=workers):
                    log = root / ".git" / "calls"
                    log.write_text("")
                    env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ["PATH"],
                               TEST_LOG=str(log), WORKERS=workers)
                    result = subprocess.run(
                        ["bash", str(root / "scripts" / script.name), "--confirm",
                         "--expected-head", head, "--prepared-image", "sha256:" + "b" * 64,
                         "--expected-baseline", "sha256:" + "a" * 64, "--release-sha", head],
                        env=env, capture_output=True, text=True)
                    calls = log.read_text()
                    self.assertIn("run --rm --no-deps --entrypoint mcp-lab mcp status", calls)
                    self.assertEqual(any(line.startswith("tag ") for line in calls.splitlines()), expect_tag,
                                     result.stderr)
                    if not expect_tag:
                        self.assertIn("Broker is busy or unreachable", result.stderr)
