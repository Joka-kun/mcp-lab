"""Run an executable in an offline Docker container with disposable inputs."""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import uuid
from contextlib import suppress
from pathlib import Path

from mcp_lab._process import ProcessResult, ProcessRunnerError, run_bounded_process
from mcp_lab.resources import (
    RUN_CPUS,
    RUN_MEMORY_BYTES,
    RUN_PIDS_LIMIT,
    RUN_TMPFS_BYTES,
)

_IMAGE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@-]{0,255}")
_ROOTLESS_USER = re.compile(r"[0-9]{1,5}:[0-9]{1,5}")
# Variable names become both a staged file name and a --env key, so they must
# be simple identifiers: no path separators, '=', whitespace or control chars.
_VAR_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")

_BOOT = """
import os
import shutil
import subprocess
import sys
from pathlib import Path


def skip_source_objects(directory, names):
    if directory == '/source':
        skipped = {
            '.state', '.env', '.beads', '.beads.gate.lock',
            '.mcp-lab-rootless-broker.json', '.aws', '.venv', '.compose-update.lock',
        }
        # A store migration quarantines the private database and the OpenSpec
        # history beside the sources; they must never reach the bounded tmpfs.
        quarantined = {
            name for name in names
            if name.startswith('.beads.migrated-') or name.startswith('openspec.migrated-')
        }
        return {name for name in names if name in skipped} | quarantined
    return {'objects'} if directory == '/source/.git' else set()


shutil.copytree('/source', '/tmp/work', symlinks=True, ignore=skip_source_objects)
os.chdir('/tmp/work')
# Tests and tools must resolve the staged candidate, never the worker image's
# baked-in /var/lib/mcp-lab checkout or state directory. Keep all test state
# ephemeral and writable on the worker's bounded /tmp tmpfs.
os.environ["MCP_LAB_ROOT"] = "/tmp/work"
os.environ["MCP_LAB_STATE_DIR"] = "/tmp/mcp-lab-state"
Path(os.environ["MCP_LAB_STATE_DIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)
# The worker image bundles components and stamps a build identity; the test
# suite must observe a clean development environment, not the image's. Mask
# both so component inventory reports nothing installed and the build SHA is
# unknown, matching a checkout run outside the image.
os.environ["MCP_LAB_BUILD_STAMP"] = "/nonexistent/mcp-lab-build-stamp.json"
os.environ.pop("MCP_LAB_BUNDLED_COMPONENTS_DIR", None)
# The source is mounted read-only. Git reads existing objects through the
# alternate and writes new objects only to the disposable local directory.
object_info = Path('.git/objects/info')
object_info.mkdir(parents=True)
(object_info / 'alternates').write_text('/source/.git/objects\\n', encoding='utf-8')
# .beads contains both tracked project metadata and private local database state.
# Restore only index entries from this exact candidate tree after skipping the
# inaccessible directory; never copy its live DB, locks or other local state.
tracked_beads = subprocess.check_output(
    ['/usr/bin/git', 'ls-files', '-z', '--', '.beads/']
).split(b'\\0')
tracked_beads = [os.fsdecode(path) for path in tracked_beads if path]
if tracked_beads:
    subprocess.run(
        ['/usr/bin/git', 'checkout-index', '--force', '--prefix=/tmp/work/', '--', *tracked_beads],
        check=True, stdout=subprocess.DEVNULL,
    )


def git(*args):
    return subprocess.check_output([
        '/usr/bin/git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', *args,
    ])

def snapshot():
    return (
        git('rev-parse', 'HEAD'), git('write-tree'),
        git('status', '--porcelain', '--untracked-files=normal'),
    )

before = snapshot()
result = subprocess.run(sys.argv[1:])
if result.returncode == 0 and (before != snapshot() or git('diff', '--name-only', '--')):
    print('worker changed the candidate checkout', file=sys.stderr)
    sys.exit(1)
sys.exit(result.returncode)
"""


def launch(
    image: str, argv: list[str], workspace: Path, home: Path,
    variables: dict[str, str], *, memory_bytes: int | None = None,
    cpus: float | None = None, timeout_seconds: int | None = None,
    pids_limit: int | None = None,
    docker_host: str = "unix:///var/run/docker.sock",
    container: str | None = None,
    rootless: bool = False,
    rootless_user: str = "0:0",
    rootless_groups: tuple[int, ...] = (),
    inputs_dir: Path | None = None,
) -> ProcessResult:
    if not _IMAGE.fullmatch(image):
        raise ValueError("invalid Docker worker image reference")
    if (
        not isinstance(rootless_user, str)
        or not _ROOTLESS_USER.fullmatch(rootless_user)
        or any(int(part) > 65535 for part in rootless_user.split(":"))
    ):
        raise ValueError("rootless worker user must be a numeric UID:GID pair in the range 0..65535")
    if any(
        not isinstance(group, int) or isinstance(group, bool) or group < 0 or group > 65535
        for group in rootless_groups
    ):
        raise ValueError("rootless worker supplementary groups must be numeric GIDs in the range 0..65535")
    if rootless_groups and not rootless:
        raise ValueError("supplementary rootless worker groups require a rootless Docker daemon")
    for key in variables:
        if not isinstance(key, str) or not _VAR_KEY.fullmatch(key):
            raise ValueError("worker variable names must be simple identifiers")
    memory = RUN_MEMORY_BYTES if memory_bytes is None else memory_bytes
    if not isinstance(memory, int) or isinstance(memory, bool) or memory < 1024 * 1024:
        raise ValueError("the worker memory limit must be an integer of at least 1 MiB")
    cpu_budget = RUN_CPUS if cpus is None else cpus
    if not isinstance(cpu_budget, (int, float)) or isinstance(cpu_budget, bool) or not 0 < cpu_budget < float("inf"):
        raise ValueError("the worker CPU limit must be a positive number")
    total = 180 if timeout_seconds is None else timeout_seconds
    if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
        raise ValueError("the worker timeout must be a positive integer")
    pids = RUN_PIDS_LIMIT if pids_limit is None else pids_limit
    if not isinstance(pids, int) or isinstance(pids, bool) or pids < 1:
        raise ValueError("the worker pids limit must be a positive integer")
    docker = shutil.which("docker", path=os.defpath)
    if docker is None:
        raise ValueError("Docker CLI is required for isolated execution on the coordinator host")
    if os.getuid() == 0:
        raise ValueError("run the Docker coordinator as a non-root user")
    container = container or f"mcp-lab-worker-{uuid.uuid4().hex}"
    command = [docker, "--host", docker_host]
    environment = {"PATH": os.defpath, "HOME": str(home), "DOCKER_CONFIG": str(home)}
    # The inputs bind source must be resolvable by the Docker daemon. The
    # Broker passes a daemon-readable directory under its staging root; the
    # fallback keeps a private temporary directory for direct local runs.
    if inputs_dir is None:
        temporary: tempfile.TemporaryDirectory | None = tempfile.TemporaryDirectory(
            prefix="worker-inputs-", dir=home)
        inputs = Path(temporary.name)
    else:
        temporary = None
        inputs = Path(inputs_dir)
        inputs.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        for key, path in variables.items():
            shutil.copyfile(path, inputs / key)
        if any(character in str(workspace) + str(inputs) for character in ',\n\r"'):
            raise ValueError("Docker worker bind source contains unsupported characters")
        # Rootless Broker and Worker use the same non-root mapped UID/GID.
        # The supplementary daemon group is read-only on the staged bind source
        # and grants the rootless daemon path traversal, never source-tree writes.
        user_flag = ["--user", rootless_user] if rootless else ["--user", f"{os.getuid()}:{os.getgid()}"]
        group_flags = [flag for group in rootless_groups for flag in ("--group-add", str(group))]
        options = [
            "--name", container, "--rm", "--pull=never", "--network=none", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--init",
            f"--memory={memory}",
            f"--cpus={cpu_budget:g}",
            f"--pids-limit={pids}",
            *user_flag, *group_flags,
            # tmpfs pages remain charged to the hard container memory limit.
            # Preserve the legacy minimum while allowing larger worker profiles.
            "--tmpfs", f"/tmp:rw,exec,nosuid,nodev,size={max(RUN_TMPFS_BYTES, memory) // (1024 * 1024)}m",
            "--mount", f"type=bind,source={workspace},target=/source,readonly",
            "--mount", f"type=bind,source={inputs},target=/inputs,readonly",
            "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp", "--env", "GIT_CONFIG_GLOBAL=/dev/null",
            "--env", "GIT_CONFIG_NOSYSTEM=1", "--env", "GIT_ALLOW_PROTOCOL=file",
        ]
        for key in variables:
            options.extend(("--env", f"{key}=/inputs/{key}"))
        worker_timeout = max(1, total - 15)
        if "MCP_LAB_CHECK_FILE" in variables:
            options.extend(("--env", f"MCP_LAB_REVIEW_BUDGET_SECONDS={worker_timeout}"))
        result = None
        try:
            result = run_bounded_process(
            [*command, "run", *options, "--entrypoint", "/usr/bin/timeout", image, "--kill-after=5", f"{worker_timeout}",
             "/usr/local/bin/python", "-c", _BOOT, *argv],
            cwd=home, environment=environment, timeout_seconds=total, max_total_output_bytes=2 * 1024 * 1024,
            )
            return result
        finally:
            # Successful runs are already removed by Docker's --rm.
            if result is None or result.returncode:
                with suppress(ProcessRunnerError):
                    run_bounded_process(
                        [*command, "rm", "-f", container],
                        cwd=home, environment=environment, timeout_seconds=10, max_total_output_bytes=4096,
                    )
    finally:
        if temporary is not None:
            temporary.cleanup()
