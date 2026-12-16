"""Standalone Compose deployment lifecycle.

One Compose project (``compose.yaml`` plus the optional
``deploy/compose.minipc.yaml`` override) runs the whole product: the ``mcp``
Core service and the ``broker`` sidecar from the same immutable image. Every
host interaction here is a fixed-argv ``docker compose`` invocation supervised
by the shared bounded process runner; no shell command strings are accepted.

The state root is bind-mounted at an identical absolute path in Core, Broker
and every Worker bind source the Broker issues, because the Docker daemon
resolves those sources on the host. ``install`` creates it, stamps the image
build identity and writes the detected host values into ``.env``.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from mcp_lab._process import ProcessResult, run_bounded_process

DEFAULT_IMAGE = "mcp-lab:local"
DEFAULT_STATE_ROOT = "/var/lib/mcp-lab/.state"
CONTAINER_UID = 65532
CONTAINER_GID = 65532
BUILD_TIMEOUT_SECONDS = 3600.0
READY_TIMEOUT_SECONDS = 240.0
READY_POLL_SECONDS = 3.0
OUTPUT_LIMIT_BYTES = 1 << 20


class DeployError(RuntimeError):
    """A deployment step failed; the message is operator-actionable."""


def _run(root: Path, argv: list[str], *, timeout: float, check: bool = True) -> ProcessResult:
    result = run_bounded_process(
        argv,
        cwd=root,
        environment=dict(os.environ),
        timeout_seconds=timeout,
        max_total_output_bytes=OUTPUT_LIMIT_BYTES,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise DeployError(f"`{' '.join(argv[:5])}` failed ({result.returncode}): {detail[-1500:]}")
    return result


def compose(root: Path, *args: str, timeout: float = 600.0, check: bool = True) -> ProcessResult:
    return _run(root, ["docker", "compose", "--project-directory", str(root), *args], timeout=timeout, check=check)


def require_docker(root: Path) -> None:
    if shutil.which("docker") is None:
        raise DeployError(
            "Docker Engine is not installed or not on PATH. "
            "Install Docker (https://docs.docker.com/engine/install/) and re-run ./mcp-lab install."
        )
    server = _run(root, ["docker", "info", "--format", "{{.ServerVersion}}"], timeout=30, check=False)
    if server.returncode != 0:
        raise DeployError(
            "Docker daemon is not reachable. Start Docker (for example `sudo systemctl start docker` "
            "or Docker Desktop) and re-run ./mcp-lab install."
        )
    plugin = _run(root, ["docker", "compose", "version"], timeout=30, check=False)
    if plugin.returncode != 0:
        raise DeployError(
            "Docker Compose plugin is missing. Install docker-compose-plugin and re-run ./mcp-lab install."
        )


def check_platform() -> None:
    system = platform.system()
    machine = platform.machine().lower()
    if system != "Linux":
        print(
            f"mcp-lab: warning: {system}/{machine} is not a qualified platform "
            "(Linux x86_64/aarch64); continuing under Docker Desktop",
            file=sys.stderr,
        )
    elif machine not in {"x86_64", "amd64", "aarch64", "arm64"}:
        print(
            f"mcp-lab: warning: architecture {machine} is not qualified (x86_64/aarch64)",
            file=sys.stderr,
        )


def read_env(root: Path) -> dict[str, str]:
    env_file = root / ".env"
    values: dict[str, str] = {}
    if not env_file.is_file():
        return values
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def write_env_values(root: Path, updates: dict[str, str]) -> None:
    """Create .env from the template and upsert the detected host values."""
    env_file = root / ".env"
    example = root / ".env.example"
    if not env_file.exists():
        if not example.is_file():
            raise DeployError(".env.example is missing from the checkout; restore it and re-run install")
        shutil.copyfile(example, env_file)
    lines = env_file.read_text(encoding="utf-8").splitlines()
    seen: set[str] = set()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.partition("=")[0].strip()
        if key in updates:
            lines[index] = f"{key}={updates[key]}"
            seen.add(key)
    for key, value in updates.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    content = "\n".join(lines) + "\n"
    # Replace atomically: an interrupted write must not leave a half-written
    # .env that the next install or compose run would misread.
    temporary = env_file.parent / f".env.tmp.{os.getpid()}"
    try:
        temporary.write_text(content, encoding="utf-8")
        mode = stat.S_IMODE(env_file.stat().st_mode) if env_file.exists() else 0o600
        temporary.chmod(mode)
        os.replace(temporary, env_file)
    finally:
        temporary.unlink(missing_ok=True)


def detect_docker_identity() -> tuple[str, str]:
    """Return (socket path, socket group GID) for the host Docker daemon."""
    socket_path = os.environ.get("DOCKER_HOST", "")
    if socket_path.startswith("unix://"):
        socket_path = socket_path[len("unix://"):]
    else:
        socket_path = "/var/run/docker.sock"
    gid = "0"
    try:
        gid = str(os.stat(socket_path).st_gid)
    except OSError:
        group = shutil.which("getent")
        if group is not None:
            try:
                result = run_bounded_process(
                    [group, "group", "docker"],
                    cwd=Path.cwd(),
                    environment=dict(os.environ),
                    timeout_seconds=10,
                    max_total_output_bytes=65_536,
                )
                if result.returncode == 0 and result.stdout.strip():
                    gid = result.stdout.strip().rsplit(":", 1)[-1]
            except (OSError, RuntimeError):
                pass
    return socket_path, gid


def git_sha(root: Path) -> str:
    result = _run(root, ["git", "rev-parse", "HEAD"], timeout=30, check=False)
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _sudo_usable(root: Path, sudo: str) -> bool:
    """True when sudo can run without a password or terminal."""
    return _run(root, [sudo, "-n", "true"], timeout=30, check=False).returncode == 0


def ensure_state_root(root: Path) -> tuple[Path, str]:
    """Create the host state root; return (path, the GID the Broker joins).

    The Broker validates that execution_root is group-traversable and owned by
    its staging GID. With root available the directory takes the container
    identity (65532:65532, mode 2710). Without root it falls back to the
    invoking user's group (mode 2770); the Broker joins that group through
    MCP_LAB_STATE_GID, so installation works on any Docker host.
    """
    state_root = Path(read_env(root).get("MCP_LAB_STATE_ROOT", DEFAULT_STATE_ROOT))
    if not state_root.is_absolute():
        raise DeployError("MCP_LAB_STATE_ROOT must be an absolute path")
    if not state_root.exists():
        sudo = shutil.which("sudo")
        try:
            state_root.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            if sudo is None or not _sudo_usable(root, sudo):
                raise DeployError(
                    f"Cannot create {state_root}: no write permission and no usable sudo. "
                    "Create it manually or set MCP_LAB_STATE_ROOT in .env to a writable path."
                ) from None
            _run(root, [sudo, "mkdir", "-p", str(state_root)], timeout=60)
    try:
        os.chown(state_root, CONTAINER_UID, CONTAINER_GID)
        os.chmod(state_root, 0o2710)
        gid = str(CONTAINER_GID)
    except (PermissionError, OSError):
        sudo = shutil.which("sudo")
        if sudo is not None and _sudo_usable(root, sudo):
            _run(root, [sudo, "chown", f"{CONTAINER_UID}:{CONTAINER_GID}", str(state_root)], timeout=60)
            _run(root, [sudo, "chmod", "2710", str(state_root)], timeout=60)
            gid = str(CONTAINER_GID)
        else:
            # No root: keep the directory's existing group and make it
            # group-writable; the Broker joins that GID through group_add.
            gid = str(os.stat(state_root).st_gid)
            os.chmod(state_root, 0o2770)
    projects = state_root / "projects"
    try:
        projects.mkdir(mode=0o2770, exist_ok=True)
    except PermissionError:
        # The state root may already be container-owned from a previous
        # install (or be on a root-only mount); create the catalog through
        # sudo in that case so re-installation stays idempotent.
        sudo = shutil.which("sudo")
        if sudo is None or not _sudo_usable(root, sudo):
            raise DeployError(
                f"Cannot create {projects}: no write permission and no usable sudo. "
                "Create it manually or set MCP_LAB_STATE_ROOT in .env to a writable path."
            ) from None
        _run(root, [sudo, "mkdir", "-p", str(projects)], timeout=60)
        _run(root, [sudo, "chmod", "2770", str(projects)], timeout=60)
    write_env_values(root, {"MCP_LAB_STATE_GID": gid})
    return state_root, gid


def build(root: Path) -> None:
    print("mcp-lab: building the pinned image (components are checksum-verified during build)...", flush=True)
    compose(root, "build", "mcp", timeout=BUILD_TIMEOUT_SECONDS)


def up(root: Path) -> None:
    compose(root, "up", "-d", timeout=300)


def _container_id(root: Path, service: str) -> str:
    result = compose(root, "ps", "-q", service, timeout=60, check=False)
    return result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""


def wait_ready(root: Path, timeout: float = READY_TIMEOUT_SECONDS) -> None:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        broker_id = _container_id(root, "broker")
        if broker_id:
            health = _run(
                root,
                ["docker", "inspect", "--format", "{{.State.Health.Status}}", broker_id],
                timeout=30,
                check=False,
            )
            last = health.stdout.strip()
            if last == "healthy":
                break
        time.sleep(READY_POLL_SECONDS)
    else:
        logs = compose(root, "logs", "--tail", "40", timeout=60, check=False)
        raise DeployError(
            f"Broker did not become healthy within {timeout:.0f}s (last status: {last or 'missing'}). "
            f"Recent logs:\n{logs.stdout[-2000:]}"
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = compose(root, "exec", "-T", "mcp", "mcp-lab", "status", timeout=120, check=False)
        if status.returncode == 0:
            return
        time.sleep(READY_POLL_SECONDS)
    raise DeployError(
        f"Core did not report ready within {timeout:.0f}s. "
        f"Recent logs:\n{compose(root, 'logs', '--tail', '40', timeout=60, check=False).stdout[-2000:]}"
    )


def smoke(root: Path) -> dict:
    result = compose(root, "exec", "-T", "mcp", "mcp-lab", "components", "list", timeout=180)
    payload = json.loads(result.stdout)
    if not isinstance(payload, list) or len(payload) != 4:
        raise DeployError(f"component smoke test failed: expected 4 developer components, got {payload!r}")
    return payload


def install(root: Path, *, skip_build: bool = False) -> dict:
    """Full idempotent installation: checks, .env, state root, build, up, smoke."""
    check_platform()
    require_docker(root)
    socket_path, docker_gid = detect_docker_identity()
    updates = {
        "MCP_LAB_DOCKER_SOCKET": socket_path,
        "MCP_LAB_DOCKER_GID": docker_gid,
        "MCP_LAB_GIT_SHA": git_sha(root),
    }
    write_env_values(root, updates)
    state_root, state_gid = ensure_state_root(root)
    if not skip_build:
        build(root)
    up(root)
    wait_ready(root)
    components = smoke(root)
    return {
        "status": "installed",
        "state_root": str(state_root),
        "state_gid": state_gid,
        "docker_socket": socket_path,
        "docker_gid": docker_gid,
        "components": [item["id"] for item in components],
    }


def start(root: Path) -> None:
    require_docker(root)
    up(root)
    wait_ready(root, timeout=120)


def stop(root: Path) -> None:
    require_docker(root)
    compose(root, "stop", timeout=120)


def restart(root: Path) -> None:
    require_docker(root)
    compose(root, "restart", timeout=300)
    wait_ready(root, timeout=120)


def logs(root: Path, service: str | None, tail: int, follow: bool) -> None:
    require_docker(root)
    argv = ["docker", "compose", "--project-directory", str(root), "logs", "--tail", str(tail)]
    if service:
        argv.append(service)
    if follow:
        # follow streams until interrupted; the bounded runner collects output
        # instead of streaming, so this one interactive path keeps Popen.
        process = subprocess.Popen(argv, cwd=root)
        try:
            process.wait()
        except KeyboardInterrupt:
            process.terminate()
            process.wait()
        return
    completed = _run(root, argv, timeout=120, check=False)
    sys.stdout.write(completed.stdout)
    if completed.stderr:
        sys.stderr.write(completed.stderr)
    if completed.returncode != 0:
        raise DeployError(f"`docker compose logs` failed ({completed.returncode})")


def update(root: Path, *, include_broker: bool = False, expected_head: str | None = None) -> None:
    require_docker(root)
    script = root / "scripts" / "compose-update.sh"
    if not script.is_file():
        raise DeployError("scripts/compose-update.sh is missing from the checkout")
    argv = ["bash", str(script), "--confirm"]
    if include_broker:
        argv.append("--include-broker")
    if expected_head is not None:
        argv.extend(("--expected-head", expected_head))
    result = _run(root, argv, timeout=BUILD_TIMEOUT_SECONDS, check=False)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if result.returncode != 0:
        raise DeployError(f"update failed ({result.returncode}); compose-update.sh retains a rollback image and state snapshot")


def uninstall(root: Path, *, purge: bool = False, confirmed: bool = False) -> None:
    require_docker(root)
    if purge and not confirmed:
        raise DeployError("uninstall --purge removes the state root; re-run with --confirm")
    compose(root, "down", timeout=180)
    if purge:
        state_root = Path(read_env(root).get("MCP_LAB_STATE_ROOT", DEFAULT_STATE_ROOT))
        sudo = shutil.which("sudo")
        if state_root.exists():
            try:
                shutil.rmtree(state_root)
            except PermissionError:
                if sudo is None or not _sudo_usable(root, sudo):
                    raise DeployError(
                        f"Cannot remove {state_root}: parts are owned by the container "
                        "identity and sudo is unavailable; remove it manually after uninstall."
                    ) from None
                _run(root, [sudo, "rm", "-rf", str(state_root)], timeout=120)
        print(f"mcp-lab: removed state root {state_root}", flush=True)


_STATE_ENV = "MCP_LAB_STATE_DIR"


def state_root_from_env(root: Path, *, env: dict[str, str] | None = None) -> Path:
    """The deployment state root recorded in the checkout .env.

    This describes the installed stack, not the registry an individual command
    happens to use; see ``invocation_state_root`` for that. Pass a parsed
    ``.env`` snapshot when the caller already needs other deployment settings.
    """
    values = read_env(root) if env is None else env
    return Path(values.get("MCP_LAB_STATE_ROOT", DEFAULT_STATE_ROOT))


def invocation_state_root(root: Path, *, deployment_root: Path | None = None) -> Path:
    """The state directory this invocation operates on.

    An explicit ``MCP_LAB_STATE_DIR`` is authoritative: a hermetic run must not
    be steered by an unrelated deployment that owns the default root on the same
    host. Without it, the deployment state root applies.
    """
    runtime = os.environ.get(_STATE_ENV)
    if runtime:
        path = Path(runtime).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{_STATE_ENV} must be an absolute path")
        return path
    return deployment_root if deployment_root is not None else state_root_from_env(root)


def container_owned_state(root: Path, *, state_dir: Path | None = None) -> bool:
    """True when the state directory is owned by the container identity.

    The host CLI cannot safely operate on such state directly (the ownership
    checks require the invoking user), so state operations are delegated to the
    Core container, which runs as that identity. Host-owned state returns False
    and keeps executing locally. ``state_dir`` selects the directory to inspect;
    it defaults to the deployment state root that ``status`` reports.
    """
    state_root = state_dir if state_dir is not None else state_root_from_env(root)
    if not state_root.exists():
        return False
    try:
        info = state_root.stat()
    except OSError:
        return False
    return info.st_uid != os.getuid()


def service_running(root: Path, service: str) -> bool:
    container = _container_id(root, service)
    if not container:
        return False
    result = _run(
        root, ["docker", "inspect", "--format", "{{.State.Running}}", container],
        timeout=30, check=False,
    )
    return result.stdout.strip() == "true"


def container_health(root: Path, service: str) -> str:
    """Docker health of a service container: healthy/unhealthy/starting/missing."""
    container = _container_id(root, service)
    if not container:
        return "missing"
    result = _run(
        root, ["docker", "inspect", "--format", "{{.State.Health.Status}}", container],
        timeout=30, check=False,
    )
    return result.stdout.strip() or "unknown"


def delegate_state_command(
    root: Path, arguments: list[str], *, timeout: float = 600.0, service: str = "mcp",
) -> ProcessResult:
    """Run ``mcp-lab <arguments>`` inside the Core container as its owner.

    Uses the running service when it is up, otherwise a short-lived isolated
    process from the same image. ``arguments`` omits the ``mcp-lab`` prefix;
    the image entrypoint supplies it for ``run`` and the explicit command for
    ``exec``.
    """
    if service_running(root, service):
        return compose(root, "exec", "-T", service, "mcp-lab", *arguments, timeout=timeout)
    return compose(root, "run", "--rm", "-T", service, *arguments, timeout=timeout)


def stop_service(root: Path, service: str) -> None:
    compose(root, "stop", service, timeout=120)


def start_service(root: Path, service: str, *, timeout: float = READY_TIMEOUT_SECONDS) -> None:
    compose(root, "up", "-d", service, timeout=300)
    wait_ready(root, timeout=timeout)