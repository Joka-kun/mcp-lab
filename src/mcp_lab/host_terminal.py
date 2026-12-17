"""One bounded Unix-socket request per command. Only the user service runs programs."""
from __future__ import annotations

import json
import os
import platform
import pwd
import re
import socket
import sys
from pathlib import Path
from typing import Any

from mcp_lab._process import ProcessRunnerError, run_bounded_process

_REQUEST = 64 * 1024
_REPLY = 512 * 1024
_CAPTURE = 32 * 1024
_NAME = re.compile(r"[^\W_][\w .-]{0,63}")


class HostError(ValueError):
    """Fixed, caller-safe reason. Never include request or config content."""


def _line(value: Any, limit: int) -> bytes:
    raw = (json.dumps(value, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if len(raw) > limit:
        raise HostError("host message too large")
    return raw


def _name(value: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or value != value.strip():
        raise HostError("invalid host alias")
    return value


def sockets() -> dict[str, str]:
    try:
        targets = json.loads(os.environ.get("MCP_LAB_HOST_SOCKETS", "{}"))
    except ValueError as exc:
        raise HostError("invalid host socket configuration") from exc
    if not isinstance(targets, dict):
        raise HostError("expected a host socket map")
    for key, path in targets.items():
        _name(key)
        if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
            raise HostError("invalid host socket path")
    return targets


def _timeout(payload: dict) -> int:
    seconds = payload.get("timeout_seconds", 30)
    if type(seconds) is not int or not 1 <= seconds <= 600:
        raise HostError("timeout must be between 1 and 600 seconds")
    return seconds


def gateway_socket() -> str | None:
    path = os.environ.get("MCP_LAB_HOST_GATEWAY")
    if path is None or path == "":
        return None
    if not path.startswith("/") or "\0" in path:
        raise HostError("invalid host gateway socket")
    return path


async def _exchange(path: str, payload: dict, timeout: int) -> dict[str, Any]:
    import asyncio

    raw = _line(payload, _REQUEST)
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_unix_connection(path, limit=_REPLY)
            try:
                writer.write(raw)
                await writer.drain()
                response = await reader.readline()
            finally:
                writer.close()
    except ValueError as exc:
        raise HostError("invalid or oversized host response") from exc
    except TimeoutError as exc:
        raise HostError("host transport timed out; command outcome unknown, check state before retrying") from exc
    except OSError as exc:
        raise HostError("host unavailable, check state before retrying") from exc
    return _parse_reply(response)


def _parse_reply(response: bytes) -> dict[str, Any]:
    if not response.endswith(b"\n") or len(response) > _REPLY:
        raise HostError("incomplete or oversized host response")
    try:
        result = json.loads(response)
    except ValueError as exc:
        raise HostError("invalid host response") from exc
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        raise HostError("invalid host response")
    return result


async def request(target: str | None, payload: dict) -> dict[str, Any]:
    static = sockets()
    gateway = gateway_socket()
    action = payload.get("action")
    if target is None and action == "devices":
        names = set(static)
        if gateway:
            try:
                reply = await _exchange(gateway, {"action": "devices"}, 5)
                if not reply["ok"] or not isinstance(reply.get("targets"), list):
                    raise HostError("invalid SSH device list")
                names |= {_name(name) for name in reply["targets"]}
            except HostError:
                return {"targets": sorted(static), "warning": "SSH list unavailable, showing static hosts only"}
        return {"targets": sorted(names)}
    name = _name(target)
    if action in ("add", "remove"):
        if name in static:
            raise HostError("a configured socket already owns this host name")
        if not gateway:
            raise HostError("SSH device enrollment is disabled on this installation")
        if action == "remove" and payload.get("confirmed") is not True:
            raise HostError("device removal requires confirmation")
        return await _exchange(gateway, {**payload, "target": name}, 43)
    timeout = _timeout(payload)
    if name in static:
        return await _exchange(static[name], payload, timeout + 3)
    if not gateway:
        raise HostError("unknown host target")
    return await _exchange(gateway, {"action": "remote", "target": name, "request": payload}, timeout + 13)


_PROGRAM_DIRS = ("/usr/local/bin", "/usr/local/sbin", "/usr/bin", "/usr/sbin", "/bin", "/sbin")
# Avoid accidentally treating a shell string or a privilege wrapper as a
# terminal operation. Installed programs can themselves start other programs.
# The opt-in trust boundary is the full user account, not this list.
_WRAPPERS = frozenset({
    "sh", "bash", "dash", "zsh", "fish", "csh", "tcsh", "ksh", "ash", "busybox",
    "env", "sudo", "sudoedit", "su", "doas", "pkexec", "setpriv", "runuser",
})


def _resolve_program(program: Any, *, privileged: bool) -> tuple[str, str]:
    if not isinstance(program, str) or not program or "\x00" in program:
        raise HostError("program must be a name or absolute path")
    path = Path(program)
    if path.name.lower() in _WRAPPERS:
        raise HostError("use a program directly and host_sudo for elevation")
    if path.is_absolute():
        candidates = [path]
    elif "/" in program or program in (".", ".."):
        raise HostError("program must be a name or absolute path")
    else:
        candidates = [Path(d) / program for d in _PROGRAM_DIRS]
        if not privileged:
            candidates.append(Path.home() / ".local/bin" / program)
    for candidate in candidates:
        if privileged and str(candidate.parent) not in _PROGRAM_DIRS:
            raise HostError("sudo requires a system program")
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if resolved.name.lower() in _WRAPPERS:
            raise HostError("shell and privilege wrappers are not supported")
        if resolved.is_file() and os.access(resolved, os.X_OK):
            # Preserve the selected executable name for multicall binaries.
            return str(candidate), str(resolved)
    raise HostError("executable program not found")


def _arguments(request: dict[str, Any]) -> list[str]:
    args = request.get("args", [])
    if not isinstance(args, list) or any(not isinstance(a, str) or "\x00" in a for a in args):
        raise HostError("args must be an array of strings")
    return args


def _metadata() -> dict[str, str]:
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        user = str(os.getuid())
    try:
        release = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        release = "Linux"
    return {"host": socket.gethostname(), "user": user, "home": str(Path.home()), "os": release}


def execute(req: dict, *, cancel_fd: int | None = None) -> dict:
    """Resolve the program on the selected host, including after consent."""
    if req == {"action": "list"}:
        return {"ok": True, **_metadata()}
    action = req.get("action", "run")
    if action not in ("run", "preview", "sudo"):
        raise HostError("invalid action")
    privileged = action != "run"
    allowed = {"program", "action", "args", "timeout_seconds"}
    if privileged:
        if action == "sudo":
            allowed.add("approved_command")
    else:
        allowed.update(("cwd", "stdin_text"))
    if req.keys() - allowed:
        raise HostError("unexpected terminal argument")
    timeout = _timeout(req)
    program, resolved = _resolve_program(req.get("program"), privileged=privileged)
    args = _arguments(req)
    stdin = None
    if privileged:
        cwd = Path("/")
        argv = ["/usr/bin/sudo", "-n", "--", program, *args]
        command = {**_metadata(), "argv": argv, "resolved": resolved,
                   "cwd": str(cwd), "timeout_seconds": timeout}
        if action == "preview":
            return {"ok": True, "command": command}
        if req.get("approved_command") != command:
            raise HostError("privileged command changed or approval missing")
    else:
        directory = req.get("cwd")
        if directory is None:
            directory = str(Path.home())
        if not isinstance(directory, str) or "\x00" in directory or not Path(directory).is_absolute():
            raise HostError("expected an absolute working directory")
        cwd = Path(directory)
        if not cwd.is_dir():
            raise HostError("working directory unavailable")
        text = req.get("stdin_text", "")
        if not isinstance(text, str) or "\x00" in text:
            raise HostError("stdin_text must be a string")
        stdin = text.encode("utf-8") or None
        argv = ["/usr/bin/setpriv", "--no-new-privs", "--", program, *args]
    # Match the executable resolver for child processes (cargo, npm, etc.).
    # Never inherit ambient PATH or add writable user paths to sudo.
    program_dirs = _PROGRAM_DIRS if privileged else (*_PROGRAM_DIRS, str(Path.home() / ".local/bin"))
    env = {"PATH": ":".join(program_dirs), "HOME": str(Path.home()),
           "LC_ALL": "C.UTF-8", "TERM": "dumb"}
    try:
        result = run_bounded_process(
            argv, cwd=cwd, environment=env, input=stdin, timeout_seconds=timeout,
            max_stream_output_bytes=_CAPTURE, capture_tail=True, cancel_fd=cancel_fd,
        )
    except ProcessRunnerError as exc:
        return {"ok": False, "error": exc.kind}
    return {"ok": result.returncode == 0, "returncode": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr,
            "stdout_truncated": result.stdout_truncated,
            "stderr_truncated": result.stderr_truncated}


def main() -> None:
    try:
        raw = sys.stdin.buffer.readline(_REQUEST + 1)
        if len(raw) > _REQUEST or not raw.endswith(b"\n"):
            raise HostError("invalid frame")
        request_data = json.loads(raw)
        if not isinstance(request_data, dict):
            raise HostError("invalid request")
        action = request_data.get("action")
        if action in ("devices", "add", "remove", "remote"):
            from mcp_lab import host_ssh

            try:
                result = host_ssh.dispatch(request_data, cancel_fd=sys.stdin.fileno())
            except host_ssh.HostError as exc:
                # The service can run as __main__ while host_ssh imports the package.
                result = {"ok": False, "error": str(exc)}
        else:
            result = execute(request_data, cancel_fd=sys.stdin.fileno())
        reply = _line(result, _REPLY)
    except HostError as exc:
        reply = _line({"ok": False, "error": str(exc)}, _REPLY)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        reply = _line({"ok": False, "error": "invalid command, request or host configuration"}, _REPLY)
    try:
        sys.stdout.buffer.write(reply)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main()
