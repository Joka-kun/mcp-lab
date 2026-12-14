"""On-demand SSH transport for the user socket. No SSH state in Core."""
from __future__ import annotations

import fcntl
import io
import json
import os
import re
import shlex
import stat
import struct
import tempfile
import zipfile
from pathlib import Path

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.host_terminal import HostError, _REPLY, _REQUEST, _line, _name, _parse_reply, _timeout

_SSH_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_REMOTE_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")
_REMOTE_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}")
# OpenSSH passes one fixed command to the remote login shell. All device
# requests follow a separate length-prefixed, trusted zipapp on stdin.
_BOOTSTRAP = """
import os, runpy, sys, tempfile
from pathlib import Path
if sys.version_info < (3, 11) or not os.access("/usr/bin/setpriv", os.X_OK):
    sys.exit(1)
size = int.from_bytes(sys.stdin.buffer.read(4), "big")
with tempfile.TemporaryDirectory() as directory:
    path = Path(directory, "terminal.zip")
    path.write_bytes(sys.stdin.buffer.read(size))
    runpy.run_path(str(path), run_name="__main__")
"""


def _destination(ssh: str) -> str:
    if not isinstance(ssh, str) or not ssh or ssh != ssh.strip() or "\x00" in ssh:
        raise HostError("invalid SSH destination")
    if _SSH_ALIAS.fullmatch(ssh):
        return ssh
    if ssh.count("@") != 1:
        raise HostError("invalid SSH destination")
    user, host = ssh.split("@")
    if not _REMOTE_USER.fullmatch(user) or not _REMOTE_HOST.fullmatch(host):
        raise HostError("invalid SSH destination")
    return ssh


def _bundle() -> bytes:
    root = Path(__file__).parent
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mcp_lab/__init__.py", b"")
        for name in ("_process.py", "host_terminal.py"):
            archive.write(root / name, f"mcp_lab/{name}")
        archive.writestr("__main__.py", "import mcp_lab.host_terminal\nmcp_lab.host_terminal.main()\n")
    return stream.getvalue()


def run_remote(ssh: str, request: dict, *, cancel_fd=None) -> dict:
    destination = _destination(ssh)
    timeout = _timeout(request)
    request_line = _line(request, _REQUEST)
    bundle = _bundle()
    if len(bundle) > _REQUEST:
        raise HostError("host bundle too large")
    payload = struct.pack(">I", len(bundle)) + bundle + request_line
    command = shlex.join(("/usr/bin/python3", "-ISB", "-c", _BOOTSTRAP))
    argv = [
        "/usr/bin/ssh", "-T",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=7",
        "-o", "UpdateHostKeys=no",
        "-o", "PermitLocalCommand=no",
        "-o", "ClearAllForwardings=yes",
        "-o", "ForwardAgent=no",
        "-o", "ForwardX11=no",
        "--", destination, command,
    ]
    try:
        result = run_bounded_process(
            argv, cwd=Path("/"), environment={"PATH": "/usr/bin:/bin"},
            timeout_seconds=timeout + 10, input=payload, keep_stdin_open=True,
            max_stream_output_bytes=_REPLY,
            cancel_fd=cancel_fd, stdout_errors="strict",
        )
    except UnicodeError as exc:
        raise HostError("invalid SSH response; command outcome unknown, check state before retrying") from exc
    except ProcessRunnerError as exc:
        raise HostError("SSH interrupted, check device state before retrying") from exc
    if result.returncode == 255:
        raise HostError("SSH failed, check the destination, verified host key and batch login")
    if result.returncode != 0:
        raise HostError("SSH helper failed, check Python 3.11+, setpriv and the remote account")
    if result.stdout_truncated:
        raise HostError("incomplete SSH response; command outcome unknown, check state before retrying")
    return _parse_reply(result.stdout.encode("utf-8"))


def _load(path: Path) -> dict[str, str]:
    # Writers replace a complete file. Readers require no lock or state creation.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise HostError("device registry unavailable") from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > _REPLY):
            raise HostError("expected a private device registry")
        try:
            data = json.load(stream)
            if not isinstance(data, dict):
                raise ValueError
            return {_name(key): _destination(value) for key, value in data.items()}
        except ValueError as exc:
            raise HostError("invalid device registry") from exc


def _change(path: Path, target: str, ssh: str | None) -> bool:
    # Serialize only the read/modify/replace. Never hold the lock during SSH.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        devices = _load(path)
        if ssh is None:
            if target not in devices:
                raise HostError("unknown host target")
            del devices[target]
        elif target in devices:
            if devices[target] != ssh:
                raise HostError("host target already in use")
            return False
        else:
            devices[target] = ssh
        raw = _line(devices, _REPLY)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            try:
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
                os.replace(out.name, path)
                os.fsync(fd)
            finally:
                Path(out.name).unlink(missing_ok=True)
        return True
    finally:
        os.close(fd)


def dispatch(req: dict, *, cancel_fd: int | None = None) -> dict:
    """Handle a single local device request. SSH destinations stay on the host."""
    path = Path.home() / ".local/state/mcp-lab/ssh-devices.json"
    if req == {"action": "devices"}:
        return {"ok": True, "targets": sorted(_load(path))}
    action = req.get("action")
    target = _name(req.get("target"))
    if action == "remove" and set(req) == {"action", "target", "confirmed"}:
        if req["confirmed"] is not True:
            raise HostError("device removal requires confirmation")
        _change(path, target, None)
        return {"ok": True, "target": target}
    existing = _load(path).get(target)
    if action == "add" and set(req) == {"action", "target", "ssh"}:
        ssh = _destination(req["ssh"])
        if existing is not None and existing != ssh:
            raise HostError("host target already in use")
        probe = run_remote(ssh, {"action": "list"}, cancel_fd=cancel_fd)
        host, user = probe.get("host"), probe.get("user")
        if (not probe["ok"] or not isinstance(host, str) or not host
                or not isinstance(user, str) or not user
                or ("@" in ssh and ssh.partition("@")[0] != user)):
            raise HostError("SSH account verification failed")
        changed = _change(path, target, ssh)
        return {"ok": True, "target": target, "host": host, "user": user, "changed": changed}
    if action == "remote" and set(req) == {"action", "target", "request"}:
        if existing is None:
            raise HostError("unknown host target")
        nested = req["request"]
        if not isinstance(nested, dict) or nested.get("action", "run") not in ("list", "run", "preview", "sudo"):
            raise HostError("invalid remote terminal request")
        return run_remote(existing, nested, cancel_fd=cancel_fd)
    raise HostError("invalid device request")
