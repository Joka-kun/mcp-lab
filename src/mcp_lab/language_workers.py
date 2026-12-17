"""Optional operator-pinned Node and Rust test worker profiles."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from mcp_lab import _process

_IMAGE_VARIABLES = {
    "node-test": "MCP_LAB_NODE_WORKER_IMAGE",
    "rust-test": "MCP_LAB_RUST_WORKER_IMAGE",
    "mixed-test": "MCP_LAB_MIXED_WORKER_IMAGE",
}
_IMAGE_PATTERN = re.compile(r"sha256:[0-9a-f]{64}\Z")
_PYTHON = "/opt/mcp-lab/.venv/bin/python"
_TAIL_BYTES = 64 * 1024
_TIMEOUT_SECONDS = 180
_NODE = ["/usr/local/bin/node", "--test-reporter=tap", "--input-type=module"]
_RUST = ["/opt/rust/bin/cargo", "test", "--locked", "--offline", "--jobs", "1",
         "--target-dir", "/tmp/rust-target"]
_UNIT = [_PYTHON, "-I", "-B", "-m", "mcp_lab.unittest_check"]

# Node 22's "node --test" counts an empty file as one successful test.
# Import the suites directly and require an actual TAP test result instead.
_NODE_DISCOVER = rb"""
import {existsSync, readdirSync} from "node:fs";
import {pathToFileURL} from "node:url";
for (const dir of ["test", "tests"]) {
  if (!existsSync(dir)) continue;
  for (const file of readdirSync(dir).sort()) {
    if (/\.test\.[cm]?js$/.test(file)) await import(pathToFileURL(dir + "/" + file));
  }
}
"""


def language_images() -> dict[str, str]:
    """The Compose overlay is opt-in and must pin all three image IDs."""
    if not any(key in os.environ for key in _IMAGE_VARIABLES.values()):
        return {}
    values = {name: os.environ.get(key, "") for name, key in _IMAGE_VARIABLES.items()}
    if not all(_IMAGE_PATTERN.fullmatch(image) for image in values.values()):
        raise ValueError("all language worker images must be sha256-pinned image IDs")
    return values


def language_profiles() -> dict[str, dict[str, object]]:
    return {
        name: {
            "worker_image": image,
            "check": [_PYTHON, "-I", "-m", "mcp_lab.language_workers", name.removesuffix("-test")],
            "memory_bytes": 1024**3,
            "cpus": 1,
            "timeout_seconds": _TIMEOUT_SECONDS,
        }
        for name, image in language_images().items()
    }


def _node_tests_passed(output: str) -> bool:
    counts = dict(re.findall(r"^# (tests|pass|fail|skipped) ([0-9]{1,9})$", output, re.MULTILINE))
    if not {"tests", "pass", "fail", "skipped"}.issubset(counts):
        return False
    tests, passed, failed, skipped = (int(counts[key]) for key in ("tests", "pass", "fail", "skipped"))
    return tests > 0 and failed == 0 and passed > 0 and passed + skipped == tests


def _rust_tests_passed(output: str) -> bool:
    # Rust may also print a final 0-test report for doctests.
    return ("test result: FAILED." not in output
            and re.search(r"^test result: ok\. [1-9]\d* passed; 0 failed; \d+ ignored;", output, re.M) is not None)


def _run(argv: list[str], cwd: Path) -> tuple[bool, str]:
    result = _process.run_bounded_process(
        argv, cwd=cwd,
        environment={
            "PATH": "/opt/rust/bin:/usr/local/bin:/usr/bin:/bin",
            "HOME": "/tmp", "TMPDIR": "/tmp", "LC_ALL": "C.UTF-8",
            "CARGO_HOME": "/tmp/cargo", "CARGO_NET_OFFLINE": "true",
            "npm_config_cache": "/tmp/npm-cache", "npm_config_offline": "true",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "MCP_LAB_ROOT": str(cwd), "MCP_LAB_STATE_DIR": "/tmp/mcp-lab-state",
        },
        input=_NODE_DISCOVER if argv == _NODE else None,
        timeout_seconds=_TIMEOUT_SECONDS, max_stream_output_bytes=_TAIL_BYTES, capture_tail=True,
    )
    if result.returncode:
        print(result.stderr[-4000:], file=sys.stderr)
        print(result.stdout[-4000:])
    return result.returncode == 0, result.stdout


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1 or arguments[0] + "-test" not in _IMAGE_VARIABLES:
        return 2
    language = arguments[0]
    cwd = Path.cwd()
    try:
        for name, command, passed in (
            ("node", _NODE, _node_tests_passed),
            ("rust", _RUST, _rust_tests_passed),
            ("python", _UNIT, None),
        ):
            if language not in (name, "mixed"):
                continue
            ok, output = _run(command, cwd)
            if not ok or (passed is not None and not passed(output)):
                print(f"{name}: check failed or no successful tests", file=sys.stderr)
                return 1
            print(f"{name}: tests passed")
    except _process.ProcessRunnerError as exc:
        print(f"check supervision failed ({exc.kind})", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
