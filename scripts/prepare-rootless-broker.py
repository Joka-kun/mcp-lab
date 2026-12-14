#!/usr/bin/env python3
"""Prepare and qualify the rootless Docker identity used by the MCP Lab Broker.

Run as the rootless Docker user (not under sudo):
  python3 scripts/prepare-rootless-broker.py --apply

The script requires a dedicated runtime directory containing only docker.sock.
It does not change the rootless daemon configuration or install a host Broker
service. Configure the daemon to create that directory/socket persistently
first — see deploy/docker-rootless-socket.conf.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterable

DEFAULT_IMAGE = "mcp-lab:local"
DEFAULT_STATE_ROOT = "/var/lib/mcp-lab/.state"
CONTAINER_UID = 65532

MAP_PROBE = r"""
import json, os

def read_map(path):
    rows = []
    for line in open(path, encoding="ascii"):
        parts = tuple(int(value) for value in line.split())
        if len(parts) != 3 or parts[2] <= 0 or min(parts) < 0:
            raise SystemExit("invalid user namespace map")
        rows.append(parts)
    return rows

def map_inside(value, rows):
    matches = [outside + value - inside for inside, outside, length in rows
               if inside <= value < inside + length]
    if len(matches) != 1:
        raise SystemExit("container ID is not mapped exactly once")
    return matches[0]

def map_outside(value, rows):
    matches = [inside + value - outside for inside, outside, length in rows
               if outside <= value < outside + length]
    if len(matches) != 1:
        raise SystemExit("host ID is not mapped exactly once")
    return matches[0]

uid = int(os.environ["MCP_LAB_PROBE_UID"])
gid = int(os.environ["MCP_LAB_PROBE_GID"])
socket_gid = int(os.environ["MCP_LAB_SOCKET_GID"])
print(json.dumps({
    "host_uid": map_inside(uid, read_map("/proc/self/uid_map")),
    "container_socket_gid": map_outside(socket_gid, read_map("/proc/self/gid_map")),
}))
"""

ACCESS_PROBE = r"""
import os, subprocess, tempfile
from pathlib import Path

state = Path(os.environ["MCP_LAB_STATE_ROOT"])
projects = Path(os.environ["MCP_LAB_PROJECTS_ROOT"])
repo = Path(os.environ["MCP_LAB_PROBE_REPO"])
stage_probe = Path(os.environ["MCP_LAB_STAGE_PROBE"])
expected_uid = int(os.environ["MCP_LAB_PROBE_UID"])
expected_gid = int(os.environ["MCP_LAB_PROBE_GID"])

assert os.getuid() == expected_uid, (os.getuid(), expected_uid)
assert os.getgid() == expected_gid, (os.getgid(), expected_gid)
assert int(os.environ["MCP_LAB_SOCKET_GID"]) in os.getgroups(), "Docker socket group is not supplementary"
assert os.access(state, os.W_OK | os.X_OK), "Broker UID cannot write shared state"
assert os.access(projects, os.R_OK | os.X_OK), "Broker UID cannot read project catalog"
assert not os.access(projects, os.W_OK | os.X_OK), "Broker unexpectedly has project-catalog write access"
assert (stage_probe / "readable.txt").read_text(encoding="utf-8") == "bind-source-ok"

common_text = subprocess.check_output(
    ["/usr/bin/git", "-c", f"safe.directory={repo}", "-C", str(repo),
     "rev-parse", "--git-common-dir"],
    text=True,
).strip()
common = Path(common_text)
if not common.is_absolute():
    common = repo / common
common = common.resolve(strict=True)
projects_real = projects.resolve(strict=True)
assert common == projects_real or projects_real in common.parents, "Git common dir escaped catalog"

for name in ("objects", "refs", "logs"):
    path = common / name
    assert path.is_dir() and os.access(path, os.W_OK | os.X_OK), f"Git metadata is not writable: {name}"

for path in (repo, repo / "README.md", common / "index", common / "config", common / "hooks"):
    if path.exists():
        writable = os.access(path, os.W_OK | (os.X_OK if path.is_dir() else 0))
        assert not writable, f"Broker unexpectedly has worktree/index/config write access: {path}"

with tempfile.NamedTemporaryFile(prefix=".mcp-lab-state-probe-", dir=state):
    pass

subprocess.run(
    ["/usr/bin/docker", "--host", "unix:///run/docker-host/docker.sock",
     "info", "--format", "{{.ID}}"],
    check=True, stdout=subprocess.DEVNULL, timeout=20,
)
print("rootless Broker identity, Docker socket, state, project ACLs and bind-source access: OK")
"""


def parse_id_map(text: str) -> tuple[tuple[int, int, int], ...]:
    """Parse and validate Linux uid_map/gid_map rows."""
    rows: list[tuple[int, int, int]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 3:
            raise ValueError(f"invalid ID map row {line_number}")
        inside, outside, length = (int(value) for value in parts)
        if min(inside, outside) < 0 or length <= 0:
            raise ValueError(f"invalid ID map range on row {line_number}")
        rows.append((inside, outside, length))
    if not rows:
        raise ValueError("ID map is empty")
    for index, (inside, outside, length) in enumerate(rows):
        for other_inside, other_outside, other_length in rows[index + 1:]:
            if inside < other_inside + other_length and other_inside < inside + length:
                raise ValueError("overlapping container ID map ranges")
            if outside < other_outside + other_length and other_outside < outside + length:
                raise ValueError("overlapping host ID map ranges")
    return tuple(rows)


def map_container_id_to_host(value: int, rows: Iterable[tuple[int, int, int]]) -> int:
    matches = [outside + value - inside for inside, outside, length in rows
               if inside <= value < inside + length]
    if len(matches) != 1:
        raise ValueError(f"container ID {value} is not mapped exactly once")
    return matches[0]


def map_host_id_to_container(value: int, rows: Iterable[tuple[int, int, int]]) -> int:
    matches = [inside + value - outside for inside, outside, length in rows
               if outside <= value < outside + length]
    if len(matches) != 1:
        raise ValueError(f"host ID {value} is not mapped exactly once")
    return matches[0]


def run(argv: list[str], *, timeout: int = 60) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"command failed ({result.returncode}): {' '.join(argv)}\n{detail}")
    return result.stdout.strip()


def docker_base(socket_dir: Path) -> list[str]:
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("Docker CLI is not installed")
    return [docker, "--host", f"unix://{socket_dir / 'docker.sock'}"]


def validate_socket_directory(socket_dir: Path) -> tuple[Path, os.stat_result, os.stat_result]:
    socket_dir = socket_dir.resolve(strict=True)
    directory_info = socket_dir.lstat()
    if not stat.S_ISDIR(directory_info.st_mode) or socket_dir.is_symlink():
        raise RuntimeError("Docker socket directory must be a real directory")
    entries = sorted(item.name for item in socket_dir.iterdir())
    if entries != ["docker.sock"]:
        raise RuntimeError(
            "Docker socket directory must contain only docker.sock; do not mount the full "
            "XDG_RUNTIME_DIR because it may expose unrelated user sockets"
        )
    socket_path = socket_dir / "docker.sock"
    socket_info = socket_path.lstat()
    if not stat.S_ISSOCK(socket_info.st_mode) or socket_path.is_symlink():
        raise RuntimeError("docker.sock must be a real Unix socket, not a symlink")
    directory_mode = stat.S_IMODE(directory_info.st_mode)
    socket_mode = stat.S_IMODE(socket_info.st_mode)
    if directory_info.st_uid != os.getuid() or socket_info.st_uid != os.getuid():
        raise RuntimeError("dedicated Docker socket directory and socket must belong to the current user")
    if directory_info.st_gid != socket_info.st_gid:
        raise RuntimeError("dedicated socket directory and socket must use the same group")
    if (directory_mode & 0o700) != 0o700 or directory_mode & 0o007 or directory_mode & 0o020:
        raise RuntimeError("dedicated socket directory must be owner-rwx/group-traversable and inaccessible to others")
    if (socket_mode & 0o600) != 0o600 or (socket_mode & 0o060) != 0o060 or socket_mode & 0o007:
        raise RuntimeError("Docker socket must be owner/group read-write and inaccessible to others")
    return socket_dir, directory_info, socket_info


def verify_rootless_daemon(docker: list[str]) -> dict[str, str]:
    security = json.loads(run(docker + ["info", "--format", "{{json .SecurityOptions}}"]))
    if not isinstance(security, list) or not any("rootless" in str(item).lower() for item in security):
        raise RuntimeError("the selected Docker daemon is not rootless; refusing production Broker setup")
    cgroup_version = run(docker + ["info", "--format", "{{.CgroupVersion}}"])
    cgroup_driver = run(docker + ["info", "--format", "{{.CgroupDriver}}"])
    if cgroup_version != "2" or cgroup_driver != "systemd":
        raise RuntimeError(
            f"rootless Docker requires cgroup v2/systemd; got {cgroup_version}/{cgroup_driver}"
        )
    server_version = run(docker + ["version", "--format", "{{.Server.Version}}"])
    return {"server_version": server_version, "cgroup_version": cgroup_version, "cgroup_driver": cgroup_driver}


def resolve_container_identity(
    docker: list[str], image: str, host_socket_gid: int, container_uid: int, container_gid: int,
) -> tuple[int, int]:
    probe = docker + [
        "run", "--rm", "--network", "none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--user", f"{container_uid}:{container_gid}",
        "--env", f"MCP_LAB_PROBE_UID={container_uid}",
        "--env", f"MCP_LAB_PROBE_GID={container_gid}",
        "--env", f"MCP_LAB_SOCKET_GID={host_socket_gid}",
        "--entrypoint", "/opt/mcp-lab/.venv/bin/python", image, "-c", MAP_PROBE,
    ]
    mapping = json.loads(run(probe))
    host_uid = int(mapping["host_uid"])
    container_socket_gid = int(mapping["container_socket_gid"])
    if host_uid == 0:
        raise RuntimeError("Broker container UID unexpectedly maps to host root")
    return host_uid, container_socket_gid


def probe_socket_access(
    docker: list[str], image: str, socket_dir: Path, container_uid: int,
    container_gid: int, container_socket_gid: int,
) -> None:
    command = docker + [
        "run", "--rm", "--network", "none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--user", f"{container_uid}:{container_gid}",
        "--group-add", str(container_socket_gid),
        "--mount", f"type=bind,src={socket_dir},dst=/run/docker-host,readonly",
        "--entrypoint", "/usr/bin/docker", image,
        "--host", "unix:///run/docker-host/docker.sock", "info", "--format", "{{.ID}}",
    ]
    run(command, timeout=30)


def sudo(*args: str) -> None:
    command = list(args) if os.geteuid() == 0 else ["sudo", *args]
    run(command, timeout=300)


def prepare_state_acl(state_root: Path, broker_host_uid: int, socket_host_gid: int) -> dict[str, int | bool]:
    if state_root.is_symlink():
        raise RuntimeError("shared state root must not be a symlink")
    parent = state_root.parent
    if not parent.is_dir():
        raise RuntimeError(f"shared state parent must already exist: {parent}")
    existed = state_root.exists()
    previous = state_root.stat() if existed else None
    parent_info = parent.stat()
    for transient_name in ("broker-home", "broker-staging"):
        transient = state_root / transient_name
        if transient.is_symlink():
            raise RuntimeError(f"transient Broker path must not be a symlink: {transient}")
        if transient.exists() and transient.lstat().st_uid != broker_host_uid:
            raise RuntimeError(
                f"stale transient Broker directory is owned by UID {transient.lstat().st_uid}: {transient}; "
                "stop the legacy Broker and remove only this transient directory before retrying"
            )
    sudo("install", "-d", "-o", str(parent_info.st_uid),
         "-g", str(socket_host_gid), "-m", "2710", str(state_root))
    sudo("chgrp", str(socket_host_gid), str(state_root))
    sudo("chmod", "2710", str(state_root))
    sudo("setfacl", "-m", f"u:{broker_host_uid}:rwx,m::rwx", str(state_root))
    # Existing Core/Broker state may predate the rootless UID mapping. Grant
    # that UID access while leaving the private Broker home and bind staging
    # tree owner/group modes under BrokerService's strict control.
    sudo("find", str(state_root), "-mindepth", "1",
         "(", "-path", str(state_root / "broker-home"), "-o",
         "-path", str(state_root / "broker-staging"), ")", "-prune", "-o",
         "(", "-type", "d", "-o", "-type", "f", ")", "-exec",
         "setfacl", "-m", f"u:{broker_host_uid}:rwX", "{}", "+")
    return {
        "state_root_existed": existed,
        "state_root_uid": previous.st_uid if previous else parent_info.st_uid,
        "state_root_gid": previous.st_gid if previous else parent_info.st_gid,
        "state_root_mode": stat.S_IMODE(previous.st_mode) if previous else 0o700,
    }


def apply_project_acl(projects_root: Path, broker_host_uid: int) -> None:
    script = Path(__file__).resolve().with_name("grant-git-publish-acl.sh")
    if not script.is_file():
        raise RuntimeError(f"Git ACL script is missing: {script}")
    command = ["sudo", "env", f"MCP_LAB_BROKER_UID={broker_host_uid}",
               "bash", str(script), str(projects_root)]
    run(command, timeout=900)


def create_bind_probe(state_root: Path, broker_host_uid: int, socket_host_gid: int) -> Path:
    import uuid

    probe = state_root / f".mcp-lab-bind-probe-{uuid.uuid4().hex}"
    sudo("install", "-d", "-o", str(broker_host_uid), "-g", str(socket_host_gid),
         "-m", "2750", str(probe))
    probe_file = probe / "readable.txt"
    descriptor, temporary_name = tempfile.mkstemp(prefix="mcp-lab-bind-probe-")
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        temporary.write_text("bind-source-ok", encoding="utf-8")
        sudo("install", "-o", str(broker_host_uid), "-g", str(socket_host_gid),
             "-m", "0640", str(temporary), str(probe_file))
    finally:
        temporary.unlink(missing_ok=True)
    return probe


def probe_all_access(
    docker: list[str], image: str, socket_dir: Path, state_root: Path, projects_root: Path,
    probe_repo: Path, probe_dir: Path, container_uid: int, container_gid: int,
    container_socket_gid: int,
) -> None:
    command = docker + [
        "run", "--rm", "--network", "none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--user", f"{container_uid}:{container_gid}",
        "--group-add", str(container_socket_gid),
        "--mount", f"type=bind,src={state_root},dst={state_root}",
        "--mount", f"type=bind,src={projects_root},dst={projects_root}",
        "--mount", f"type=bind,src={socket_dir},dst=/run/docker-host,readonly",
        "--env", f"MCP_LAB_STATE_ROOT={state_root}",
        "--env", f"MCP_LAB_PROJECTS_ROOT={projects_root}",
        "--env", f"MCP_LAB_PROBE_REPO={probe_repo}",
        "--env", f"MCP_LAB_STAGE_PROBE={probe_dir}",
        "--env", f"MCP_LAB_PROBE_UID={container_uid}",
        "--env", f"MCP_LAB_PROBE_GID={container_gid}",
        "--env", f"MCP_LAB_SOCKET_GID={container_socket_gid}",
        "--entrypoint", "/opt/mcp-lab/.venv/bin/python", image, "-c", ACCESS_PROBE,
    ]
    run(command, timeout=90)


def update_env_file(path: Path, values: dict[str, str]) -> None:
    if path.is_symlink():
        raise RuntimeError("Compose env file must not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    keys = set(values)
    kept = [line for line in existing if not any(line.startswith(f"{key}=") for key in keys)]
    for key, value in values.items():
        if any(char in value for char in "\n\r'"):
            raise ValueError(f"unsupported character in {key}")
        kept.append(f"{key}='{value}'")
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("\n".join(kept).rstrip() + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def remove_env_keys(path: Path, keys: set[str]) -> None:
    if not path.exists():
        return
    if path.is_symlink():
        raise RuntimeError("Compose env file must not be a symlink")
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if not any(line.startswith(f"{key}=") for key in keys)]
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("\n".join(kept).rstrip() + ("\n" if kept else ""), encoding="utf-8")
    os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
    os.replace(temporary, path)


def rollback_setup(receipt_path: Path, env_file: Path) -> None:
    if not receipt_path.is_file() or receipt_path.is_symlink():
        raise RuntimeError(f"setup receipt is missing or unsafe: {receipt_path}")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    uid = int(receipt["broker_host_uid"])
    projects_root = Path(receipt["projects_root"])
    state_root = Path(receipt["state_root"])
    # The mapped UID is allocated from the rootless daemon's subordinate range;
    # these ACL entries were created by this setup and are safe to remove.
    sudo("setfacl", "-R", "-x", f"u:{uid}", str(projects_root))
    sudo("find", str(projects_root), "-type", "d", "-exec", "setfacl",
         "-x", f"d:u:{uid}", "{}", "+")
    sudo("setfacl", "-x", f"u:{uid}", str(state_root))
    sudo("find", str(state_root), "-mindepth", "1",
         "(", "-path", str(state_root / "broker-home"), "-o",
         "-path", str(state_root / "broker-staging"), ")", "-prune", "-o",
         "(", "-type", "d", "-o", "-type", "f", ")", "-exec",
         "setfacl", "-x", f"u:{uid}", "{}", "+")
    sudo("chown", f"{receipt['state_root_uid']}:{receipt['state_root_gid']}", str(state_root))
    sudo("chmod", oct(int(receipt["state_root_mode"]))[2:], str(state_root))
    remove_env_keys(env_file, {"MCP_LAB_DOCKER_SOCKET_DIR", "MCP_LAB_BROKER_DOCKER_GID", "MCP_LAB_ROOTLESS_WORKER_GID"})
    receipt_path.unlink()
    print("Rootless Broker ACL entries removed; project/state data was preserved.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker-socket-dir", type=Path,
                        default=Path(os.environ.get("MCP_LAB_DOCKER_SOCKET_DIR",
                                                    f"{os.environ.get('XDG_RUNTIME_DIR', '/run/user/' + str(os.getuid()))}/mcp-lab-docker")))
    parser.add_argument("--projects-root", type=Path,
                        default=Path(os.environ["MCP_LAB_PROJECTS_ROOT"]) if os.environ.get("MCP_LAB_PROJECTS_ROOT") else None)
    parser.add_argument("--state-root", type=Path,
                        default=Path(os.environ.get("MCP_LAB_STATE_ROOT", DEFAULT_STATE_ROOT)))
    parser.add_argument("--probe-repo", type=Path,
                        default=Path(os.environ["MCP_LAB_PROBE_REPO"]) if os.environ.get("MCP_LAB_PROBE_REPO") else None)
    parser.add_argument("--image", default=os.environ.get("MCP_LAB_IMAGE", DEFAULT_IMAGE))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--container-uid", type=int, default=CONTAINER_UID)
    parser.add_argument("--container-gid", type=int, default=65532)
    parser.add_argument("--apply", action="store_true", help="apply ACLs and write Compose identity values to .env")
    parser.add_argument("--rollback", action="store_true", help="remove this setup's ACL entries and restore state-root owner/mode")
    parser.add_argument("--receipt-file", type=Path, default=Path(".mcp-lab-rootless-broker.json"))
    args = parser.parse_args()
    if args.projects_root is None:
        parser.error("--projects-root or MCP_LAB_PROJECTS_ROOT is required")

    try:
        if args.rollback:
            rollback_setup(args.receipt_file, args.env_file)
            return 0
        if not args.apply:
            raise RuntimeError("pass --apply to prepare ACLs and write the Compose environment")
        if os.geteuid() == 0:
            raise RuntimeError("run as the rootless Docker user, not under sudo; sudo is used only for ACL changes")
        if any("," in str(path) for path in (args.docker_socket_dir, args.projects_root, args.state_root)):
            raise RuntimeError("paths containing commas are not supported by Docker --mount syntax")
        socket_dir, directory_info, socket_info = validate_socket_directory(args.docker_socket_dir)
        projects_root = args.projects_root.resolve(strict=True)
        if not projects_root.is_dir():
            raise RuntimeError("project catalog root must be an existing directory")
        state_root = args.state_root.absolute()
        docker = docker_base(socket_dir)
        daemon = verify_rootless_daemon(docker)
        image_id = run(docker + ["image", "inspect", "--format", "{{.Id}}", args.image])
        host_uid, container_socket_gid = resolve_container_identity(
            docker, args.image, socket_info.st_gid, args.container_uid, args.container_gid,
        )
        probe_socket_access(
            docker, args.image, socket_dir, args.container_uid, args.container_gid, container_socket_gid,
        )

        probe_repo = args.probe_repo or (projects_root / "MCP_Lab")
        probe_repo = probe_repo.resolve(strict=True)
        if not probe_repo.is_dir():
            raise RuntimeError("probe repository must be an existing directory below the project catalog")
        if projects_root != probe_repo and projects_root not in probe_repo.parents:
            raise RuntimeError("probe repository escapes the configured project catalog")

        previous_receipt = None
        if args.receipt_file.exists():
            if args.receipt_file.is_symlink():
                raise RuntimeError("setup receipt must not be a symlink")
            previous_receipt = json.loads(args.receipt_file.read_text(encoding="utf-8"))
            if (previous_receipt.get("projects_root") != str(projects_root)
                    or previous_receipt.get("state_root") != str(state_root)
                    or int(previous_receipt.get("broker_host_uid", -1)) != host_uid):
                raise RuntimeError("an existing setup receipt belongs to a different mapping; rollback it first")
        current_state_backup = prepare_state_acl(state_root, host_uid, socket_info.st_gid)
        state_backup = previous_receipt["state_root_before"] if previous_receipt else current_state_backup
        receipt = {
            "docker_socket_dir": str(socket_dir),
            "broker_host_uid": host_uid,
            "socket_host_gid": socket_info.st_gid,
            "projects_root": str(projects_root),
            "state_root": str(state_root),
            "state_root_before": state_backup,
            "qualified": False,
            "state_root_uid": int(state_backup["state_root_uid"]),
            "state_root_gid": int(state_backup["state_root_gid"]),
            "state_root_mode": int(state_backup["state_root_mode"]),
        }
        args.receipt_file.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(args.receipt_file, 0o600)
        apply_project_acl(projects_root, host_uid)
        probe_dir = create_bind_probe(state_root, host_uid, socket_info.st_gid)
        try:
            probe_all_access(
                docker, args.image, socket_dir, state_root, projects_root, probe_repo, probe_dir,
                args.container_uid, args.container_gid, container_socket_gid,
            )
        finally:
            sudo("rm", "-rf", str(probe_dir))

        update_env_file(args.env_file, {
            "MCP_LAB_DOCKER_SOCKET_DIR": str(socket_dir),
            "MCP_LAB_BROKER_DOCKER_GID": str(socket_info.st_gid),
            "MCP_LAB_ROOTLESS_WORKER_GID": str(container_socket_gid),
        })
        receipt.update({
            "qualified": True,
            "docker_server": daemon,
            "docker_image": args.image,
            "docker_image_id": image_id,
            "docker_socket_inode": socket_info.st_ino,
            "docker_socket_mode": oct(stat.S_IMODE(socket_info.st_mode)),
            "docker_socket_owner_uid": socket_info.st_uid,
            "docker_socket_group_gid": socket_info.st_gid,
            "broker_container_uid": args.container_uid,
            "broker_container_gid": container_socket_gid,
            "probe_repository": str(probe_repo),
        })
        args.receipt_file.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(receipt, indent=2, sort_keys=True))
        print(f"Compose identity written to {args.env_file}; restart Broker/Core with the Docker Compose deployment.")
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
