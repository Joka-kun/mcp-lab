"""Owner-only systemd socket service. One process per accepted request."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path

from mcp_lab._process import run_bounded_process
from mcp_lab.orchestrator import _write
from mcp_lab.github import repository_name
from mcp_lab.state import resolve_workspace

SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
SOURCES = ("local", "github", "rollback")


def checked(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("invalid release identity")
    return value


class Updater:
    def __init__(self, root: Path, journal: Path):
        self.root = root
        self.journal = journal
        journal.mkdir(parents=True, mode=0o700, exist_ok=True)
        if journal.is_symlink() or journal.stat().st_uid != os.getuid() or journal.stat().st_mode & 0o077:
            raise ValueError("private update journal required")

    def run(self, *argv, timeout=30, cwd=None):
        env = {k: os.environ[k] for k in ("HOME", "COMPOSE_PROJECT_NAME", "COMPOSE_FILE",
               "MCP_LAB_IMAGE", "XDG_RUNTIME_DIR", "DOCKER_HOST") if k in os.environ}
        env.update(PATH="/usr/bin:/bin:/usr/local/bin", LC_ALL="C.UTF-8", GIT_TERMINAL_PROMPT="0",
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file:https")
        result = run_bounded_process(list(argv), cwd=cwd or self.root, environment=env,
                                     timeout_seconds=timeout, max_total_output_bytes=32*1024*1024,
                                     max_stream_output_bytes=1048576, capture_tail=True)
        if result.returncode or (result.stdout_truncated and argv[0] == "curl"):
            raise ValueError("operator command failed")
        return result.stdout.strip()

    def checkout(self):
        if Path(self.run("git", "rev-parse", "--show-toplevel")) != self.root:
            raise ValueError("deployment must be a Git root")
        if self.run("git", "status", "--porcelain", "--untracked-files=normal"):
            raise ValueError("deployment checkout is dirty")
        return checked(self.run("git", "rev-parse", "HEAD"), SHA)

    def current(self):
        compose = ("docker", "compose", "--project-directory", str(self.root))
        container = checked(self.run(*compose, "ps", "-q", "mcp"), re.compile("[0-9a-f]{12,64}"))
        image = checked(self.run("docker", "inspect", "--format", "{{.Image}}", container), IMAGE)
        stamp = json.loads(self.run(*compose, "exec", "-T", "mcp", "cat", "/opt/mcp-lab/build.json"))
        return {"sha": checked(stamp["git_sha"], SHA), "image": image}

    def origin(self, source):
        if source == "local":
            _, path = resolve_workspace(os.environ["MCP_LAB_UPDATE_LOCAL_ID"])
            return str(path)
        repo = repository_name(os.environ["MCP_LAB_UPDATE_REPOSITORY"])
        return f"https://github.com/{repo}.git"

    def revision(self, source):
        origin = self.origin(source)
        if source == "local":
            path = Path(origin)
            if self.run("git", "rev-parse", "--show-toplevel", cwd=path) != origin:
                raise ValueError("local workspace must be a Git root")
            if self.run("git", "status", "--porcelain", cwd=path):
                raise ValueError("local checkout is dirty")
            return checked(self.run("git", "rev-parse", "HEAD", cwd=path), SHA)
        # Resolve the upstream default branch without mutating either checkout.
        output = self.run("git", "-c", "http.followRedirects=false", "ls-remote", "--symref", origin, "HEAD")
        ref, head = output.splitlines()
        if ref != "ref: refs/heads/main\tHEAD":
            raise ValueError("expected protected main")
        return checked(head.removesuffix("\tHEAD"), SHA)

    def check_main(self, sha):
        repo = repository_name(os.environ["MCP_LAB_UPDATE_REPOSITORY"])
        url = f"https://api.github.com/repos/{repo}/commits/{checked(sha, SHA)}/check-runs"
        data = json.loads(self.run("curl", "-q", "--fail", "--silent", "--max-time", "25",
                                   url + "?filter=latest&per_page=100"))
        runs = data["check_runs"]
        if data["total_count"] != len(runs):
            raise ValueError("incomplete check evidence")
        for name in ("MCP Core and upstream contracts", "Gitleaks"):
            matches = [r for r in runs if r["name"] == name and r["app"]["id"] == 15368]
            if not matches or any(r["head_sha"] != sha or r["conclusion"] != "success" for r in matches):
                raise ValueError("missing or failed GitHub check")

    def build(self, plan):
        if plan["source"] == "github":
            self.check_main(plan["target_sha"])
        with tempfile.TemporaryDirectory(dir=self.journal) as work:
            dest = Path(work) / "source"
            self.run("git", "-c", "http.followRedirects=false", "clone", "--no-local", "--depth=1",
                     "--no-tags", "--", self.origin(plan["source"]), str(dest), timeout=600)
            if self.run("git", "rev-parse", "HEAD", cwd=dest) != plan["target_sha"]:
                raise ValueError("source changed")
            iid = Path(work) / "image"
            self.run("docker", "build", "--iidfile", str(iid), "--build-arg",
                     "MCP_LAB_GIT_SHA=" + plan["target_sha"], ".", cwd=dest, timeout=3600)
            return checked(iid.read_text().strip(), IMAGE)

    def deploy(self, plan, image):
        self.run(str(self.root / "scripts/compose-update.sh"), "--confirm", "--expected-head",
                 plan["deployment_head"], "--prepared-image", checked(image, IMAGE),
                 "--expected-baseline", plan["baseline"]["image"], "--release-sha",
                 plan["target_sha"], timeout=7200)

    def history(self, offset=0):
        if type(offset) is not int or offset < 0:
            raise ValueError("invalid history offset")
        paths = sorted(self.journal.glob("*.json"), reverse=True)
        return [json.loads(p.read_bytes()) for p in paths[offset:offset+20]]

    def previous(self, current):
        for path in sorted(self.journal.glob("*.json"), reverse=True):
            record = json.loads(path.read_bytes())
            if record["status"] in ("updated", "rolled_back"):
                if record["installed"] != current:
                    break
                return record["baseline"]
        raise ValueError("no matching prior release")

    def preview(self, source):
        if source not in SOURCES:
            raise ValueError("unknown source")
        current = self.current()
        back = self.previous(current) if source == "rollback" else None
        target = back["sha"] if back else self.revision(source)
        if target == current["sha"]:
            raise ValueError("already installed")
        last = self.history()
        if last and last[0]["status"] in ("started", "deploying", "unknown"):
            raise ValueError("inspect unresolved update before retrying")
        plan = dict(source=source, baseline=current, target_sha=target, rollback_image=back and back["image"],
                    deployment_head=self.checkout(), previous_job=last[0]["job_id"] if last else None)
        plan["plan_id"] = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        return plan

    def handle(self, request, reply):
        action = request["action"]
        source = request.get("source")
        if action == "history":
            offset = request.get("offset", 0)
            rows = self.history(offset)
            return reply(dict(records=rows, next_offset=offset+20 if len(rows) == 20 else None))
        if action == "status":
            result = {"installed": self.current(), "recent": self.history()[:1]}
            for name in ("local", "github"):
                try:
                    result[name] = self.revision(name)
                except (KeyError, OSError, ValueError, RuntimeError):
                    result[name] = None
            return reply(result)
        if action == "preview":
            return reply(self.preview(source))
        if (action not in ("apply", "rollback") or request.get("confirmed") is not True
                or (source == "rollback") != (action == "rollback")):
            raise ValueError("explicit matching confirmation required")
        with (self.journal / "update.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            plan = self.preview(source)
            if request.get("plan_id") != plan["plan_id"]:
                raise ValueError("preview changed")
            job = f"{time.time_ns():020d}-{plan['plan_id']}"
            path = self.journal / (job + ".json")
            record = dict(plan, job_id=job, status="started", started_at=int(time.time()))

            def save():
                _write(path, json.dumps(record, sort_keys=True).encode())

            save()
            try:
                reply({"job_id": job, "status": "started"})
            except OSError:
                pass  # The host owns the transaction after the durable admission.
            try:
                image = plan["rollback_image"] or self.build(plan)
                if source != "rollback" and self.revision(source) != plan["target_sha"]:
                    raise ValueError("source changed during build")
                if self.current() != plan["baseline"]:
                    raise ValueError("installed release changed")
                record.update(status="deploying", candidate_image=image)
                save()
                self.deploy(plan, image)
                installed = self.current()
                if installed != {"sha": plan["target_sha"], "image": image}:
                    raise ValueError("unexpected installed release")
                record.update(installed=installed, status="rolled_back" if action == "rollback" else "updated")
            except Exception:
                record["status"] = "unknown" if record["status"] == "deploying" else "failed"
            record["finished_at"] = int(time.time())
            save()


def main():
    os.umask(0o077)
    sent = False

    def reply(data):
        nonlocal sent
        sent = True
        with socket.fromfd(1, socket.AF_UNIX, socket.SOCK_STREAM) as output:
            output.settimeout(5)
            output.sendall((json.dumps({"ok": True, **data}) + "\n").encode())

    try:
        with socket.fromfd(0, socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(10)
            with peer.makefile("rb") as stream:
                line = stream.readline(2049)
        if len(line) > 2048 or not line.endswith(b"\n"):
            raise ValueError("invalid request")
        _, root = resolve_workspace(os.environ["MCP_LAB_UPDATE_INSTALL_ID"])
        Updater(root, Path(os.environ["STATE_DIRECTORY"]) / "updates").handle(json.loads(line), reply)
    except Exception:
        if not sent:
            print(json.dumps({"ok": False, "error": "Update refused. Check configuration, history and preview."}),
                  flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
