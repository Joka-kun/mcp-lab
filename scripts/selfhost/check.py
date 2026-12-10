#!/opt/mcp-lab/.venv/bin/python3
"""Self-hosted execution proof verification.

Runs inside an isolated MCP Lab Docker worker against the PATCHED staged
checkout (mounted read-only at /source). Verifies the executor's patch was
applied and that every worker isolation guarantee holds.
"""
import os
import sys
from pathlib import Path

source = Path("/source")

# 0. MCP Lab must operate on the staged checkout with disposable writable state,
# never on the worker image's baked-in product root or read-only source mount.
workspace = Path(os.environ.get("MCP_LAB_ROOT", ""))
state = Path(os.environ.get("MCP_LAB_STATE_DIR", ""))
if workspace != Path("/tmp/work") or not workspace.is_dir():
    sys.stderr.write("MCP_LAB_ROOT is not bound to the staged checkout\\n")
    sys.exit(1)
if state != Path("/tmp/mcp-lab-state") or not state.is_dir():
    sys.stderr.write("MCP_LAB_STATE_DIR is not bound to disposable worker state\\n")
    sys.exit(1)
state_probe = state / "write-probe"
try:
    state_probe.write_text("ok", encoding="utf-8")
    state_probe.unlink()
except OSError as exc:
    sys.stderr.write(f"disposable worker state is not writable: {exc}\\n")
    sys.exit(1)

# 1. The executor's patch must have been applied: SELFHOST_PROOF.md exists.
proof = source / "SELFHOST_PROOF.md"
if not proof.is_file():
    sys.stderr.write("patch not applied: /source/SELFHOST_PROOF.md is missing\n")
    sys.exit(1)
content = proof.read_text()
if "Self-Hosted Execution Proof" not in content:
    sys.stderr.write("proof marker missing from SELFHOST_PROOF.md\n")
    sys.exit(1)

# 2. Isolation: no network access (only the header line should be present).
route = Path("/proc/net/route")
lines = route.read_text().splitlines()
if len(lines) > 1:
    sys.stderr.write(f"network access detected: {len(lines)} route lines\n")
    sys.exit(1)

# 3. Isolation: no Docker socket inside the worker.
if Path("/var/run/docker.sock").exists():
    sys.stderr.write("Docker socket is accessible inside the worker\n")
    sys.exit(1)

# 4. Isolation: read-only rootfs (writing to / must fail).
try:
    Path("/selfhost_write_probe").write_text("x")
except OSError:
    # Any write failure (EROFS on a read-only rootfs, EACCES, etc.) confirms
    # the worker filesystem is not writable.
    pass
else:
    sys.stderr.write("read-only rootfs is not enforced\n")
    sys.exit(1)

# 5. Isolation: non-root user and zero effective capabilities.
if os.getuid() == 0:
    sys.stderr.write("worker is running as root\n")
    sys.exit(1)
cap_eff = Path("/proc/self/status").read_text()
for line in cap_eff.splitlines():
    if line.startswith("CapEff:"):
        if int(line.split(":", 1)[1].strip(), 16) != 0:
            sys.stderr.write(f"worker has effective capabilities: {line}\n")
            sys.exit(1)
        break

print(
    "SELFHOST PROOF CHECK PASSED: patch applied, network isolated, "
    "no docker socket, read-only rootfs, non-root with zero capabilities"
)
