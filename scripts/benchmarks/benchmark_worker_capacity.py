"""Optional host-only Docker capacity smoke; not a Broker throughput test."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid


WORKER_CODE = (
    'import pathlib,time,sys; p=pathlib.Path("/gate/release"); '
    'end=time.monotonic()+120; print("ready",flush=True)\n'
    'while not p.exists() and time.monotonic()<end: time.sleep(0.1)\n'
    'sys.exit(0 if p.exists() else 1)'
)


def docker(*args: str, timeout: int = 25, endpoint: str | None = None) -> str:
    command = ["docker"]
    env = None
    if endpoint is not None:
        command.extend(["--host", endpoint])
        env = os.environ.copy()
        env.pop("DOCKER_CONTEXT", None)
        env.pop("DOCKER_HOST", None)
    result = subprocess.run([*command, *args], capture_output=True, text=True,
                            timeout=timeout, env=env)
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[:500])
    return result.stdout.strip()


def local_docker_endpoint() -> str:
    """Resolve the CLI-selected daemon once and refuse nonlocal fixtures."""
    context = os.environ.get("DOCKER_CONTEXT")
    host = os.environ.get("DOCKER_HOST")
    if context or not host:
        args = ["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]
        if context:
            args.append(context)
        endpoint = docker(*args)
    else:
        endpoint = host
    if not endpoint.startswith("unix:///"):
        raise RuntimeError("the fixture requires a local Docker daemon")
    return endpoint


def available_mib() -> int:
    lines = Path("/proc/meminfo").read_text().splitlines()
    return int(next(line.split()[1] for line in lines if line.startswith("MemAvailable:"))) // 1024


def benchmark(image: str, maximum: int) -> dict:
    run_docker = partial(docker, endpoint=local_docker_endpoint())
    if available_mib() < 8192 + maximum * 128:
        raise RuntimeError("insufficient host headroom for selected capacity")
    label = "mcp-lab-scale-smoke=" + uuid.uuid4().hex
    start = time.monotonic()
    initial_memory = available_mib()
    ids = []
    steps = []
    errors = []
    with tempfile.TemporaryDirectory(prefix="mcplab-capacity-") as directory:
        os.chmod(directory, 0o755)
        def launch(_index):
            return run_docker(
                "run", "-d", "--pull", "never", "--label", label,
                "--network", "none", "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "--memory", "128m", "--memory-swap", "128m",
                "--cpus", "0.125", "--pids-limit", "64", "--user", "65532:65532",
                "--mount", f"type=bind,src={directory},dst=/gate,readonly",
                "--entrypoint", "/opt/mcp-lab/.venv/bin/python", image, "-c", WORKER_CODE,
            )
        try:
            for target in sorted({n for n in (8, 16, 32, 64, maximum) if n <= maximum}):
                if available_mib() < 8192:
                    errors.append("host headroom floor reached")
                    break
                with ThreadPoolExecutor(max_workers=8) as pool:
                    for future in as_completed(pool.submit(launch, i) for i in range(len(ids), target)):
                        try:
                            ids.append(future.result())
                        except (RuntimeError, subprocess.TimeoutExpired) as exc:
                            errors.append(str(exc))
                active = run_docker("ps", "-q", "--filter", "label=" + label).splitlines()
                steps.append({"target": target, "running": len(active),
                              "elapsed_s": round(time.monotonic() - start, 3),
                              "available_mib": available_mib()})
                if len(active) != target:
                    break
            stats = []
            if ids:
                raw = run_docker("stats", "--no-stream", "--format", "{{json .}}", *ids)
                stats = [json.loads(line) for line in raw.splitlines() if line.startswith("{")]
            Path(directory, "release").touch()
            with ThreadPoolExecutor(max_workers=8) as pool:
                exits = list(pool.map(lambda i: run_docker("wait", i, timeout=20), ids))
            result = {
                "image": image, "profile": "0.125 CPU / 128 MiB / 64 PIDs",
                "steps": steps, "created": len(ids),
                "exit_zero": sum(code == "0" for code in exits),
                "initial_available_mib": initial_memory, "errors": errors,
                "memory_samples": [sample.get("MemUsage") for sample in stats],
                "cpu_samples": [sample.get("CPUPerc") for sample in stats],
                "elapsed_s": round(time.monotonic() - start, 3),
            }
        finally:
            # Only remove containers with this invocation's unguessable label.
            owned = run_docker("ps", "-aq", "--filter", "label=" + label).splitlines()
            if owned:
                run_docker("rm", "-f", *owned, timeout=30)
        result["remaining_test_containers"] = len(
            run_docker("ps", "-aq", "--filter", "label=" + label).splitlines()
        )
    return result



def broker_benchmark(image: str, maximum: int, hold_seconds: int) -> dict:
    """Run real lightweight workflows in a new registry on a local Docker host."""
    import collections
    import sys
    import threading

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from mcp_lab.broker import BrokerConfig, BrokerServer, BrokerService
    from mcp_lab.orchestrator import get_run, start_run, work_queue
    from mcp_lab.state import register_workspace

    if available_mib() < 4096 + maximum * 128:
        raise RuntimeError("insufficient host headroom")
    endpoint = local_docker_endpoint()
    run_docker = partial(docker, endpoint=endpoint)
    if "rootless" in run_docker("info", "--format", "{{json .SecurityOptions}}"):
        raise RuntimeError("use the separately qualified local rootful fixture; do not change daemon permissions")
    with tempfile.TemporaryDirectory(prefix="mcplab-broker-capacity-") as directory:
        root = Path(directory)
        projects = root / "projects"
        repo = projects / "fixture"
        repo.mkdir(parents=True)
        state = root / "state"
        state.mkdir()
        state.chmod(0o2710)
        socket = root / "broker.sock"
        os.environ.update(
            MCP_LAB_STATE_DIR=str(state / "registry"), MCP_LAB_EXECUTION_MODE="broker",
            MCP_LAB_BROKER_SOCKET=str(socket), MCP_LAB_PROJECTS_ROOT=str(projects),
            MCP_LAB_ROOT=str(Path(__file__).resolve().parents[2]),
        )
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repo, text=True, timeout=30)
        git("init", "-q")
        (repo / "value.txt").write_text("before\n")
        git("add", "value.txt")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")
        candidate = root / "candidate.diff"
        candidate.write_text("diff --git a/value.txt b/value.txt\n--- a/value.txt\n+++ b/value.txt\n@@ -1 +1 @@\n-before\n+after\n")
        workspace = register_workspace("scale-fixture", repo).id
        config = BrokerConfig(
            socket_path=socket, execution_root=state, data_dir=root / "broker-data",
            workspace_root=projects, docker_endpoint=endpoint, image_allowlist=(image,),
            max_concurrent_workers=0, max_total_cpus=16, live_host_guard=True,
            max_total_memory_bytes=max(12 * 1024**3, maximum * 128 * 1024**2), max_total_pids=64 * maximum,
            allowed_peer_uids=(os.getuid(),),
        )
        service = BrokerService(config)
        server = BrokerServer(service, config)
        server.start()
        runs = []
        stop = threading.Event()
        observed = {"reservations": 0, "containers": 0, "min_available_mib": available_mib(), "peak_controller_fds": 0}
        def owned_containers():
            with service._lock:
                return {worker.container for worker in service._workers.values()}
        def monitor():
            while not stop.is_set():
                try:
                    observed["peak_controller_fds"] = max(observed["peak_controller_fds"], len(list(Path("/proc/self/fd").iterdir())))
                    totals = service._store.current_totals()
                    observed["reservations"] = max(observed["reservations"], totals["workers"])
                    observed["min_available_mib"] = min(observed["min_available_mib"], available_mib())
                    names = set(run_docker("ps", "--format", "{{.Names}}").splitlines())
                    observed["containers"] = max(observed["containers"], len(names & owned_containers()))
                except (RuntimeError, subprocess.TimeoutExpired) as exc:
                    observed["monitor_error"] = str(exc)
                stop.wait(0.25)
        observer = threading.Thread(target=monitor, daemon=True)
        try:
            code = (
                'from pathlib import Path; import time; '
                'assert Path("value.txt").read_text()=="after\\n"; '
                f'time.sleep({hold_seconds}); print("verified")'
            )
            for i in range(maximum):
                run = start_run(
                    workspace, f"isolated qualification {i}",
                    ["/opt/mcp-lab/.venv/bin/python", "-c", code],
                    worker_image=image, queue=True, patch=candidate,
                    request_key=f"scale-{i}", resource_memory_bytes=128 * 1024**2,
                    resource_cpus=0.125, resource_timeout_seconds=90,
                )
                runs.append(run["id"])
            observer.start()
            started = time.monotonic()
            rc = work_queue(once=True, jobs=0)
            records = [get_run(run) for run in runs]
            result = {
                "rc": rc, "counts": dict(collections.Counter(run["status"] for run in records)),
                "observed": observed, "elapsed_s": round(time.monotonic() - started, 3),
                "final_reservations": service._store.current_totals(),
                "failures": [{"status": run["status"], "error": (run.get("attempts") or [{}])[-1].get("error")}
                             for run in records if run["status"] != "verified"],
                "source_clean": git("status", "--porcelain") == "",
                "hold_seconds": hold_seconds,
                "worker_count_limit": config.max_concurrent_workers,
                "fd_limit": __import__("resource").getrlimit(__import__("resource").RLIMIT_NOFILE)[0],
            }
        finally:
            stop.set()
            if observer.is_alive():
                observer.join(timeout=30)
            server.stop()
            leftover = set(run_docker("ps", "-a", "--format", "{{.Names}}").splitlines()) & owned_containers()
            if leftover:
                run_docker("rm", "-f", *sorted(leftover), timeout=30)
            service.close()
        result["cleanup_removed"] = len(leftover)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--image", default="mcp-lab:local")
    parser.add_argument("--broker", action="store_true", help="qualify real workflows on a disposable local Broker")
    parser.add_argument("--hold-seconds", type=int, choices=range(5, 31), default=18)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    if args.broker:
        result = broker_benchmark(args.image, args.workers, args.hold_seconds)
        print(json.dumps(result, indent=2))
        return int(result["rc"] != 0 or result["counts"].get("verified") != args.workers
                   or result["observed"]["containers"] != args.workers
                   or result["final_reservations"]["workers"] != 0
                   or not result["source_clean"] or result["cleanup_removed"] != 0)
    result = benchmark(args.image, args.workers)
    print(json.dumps(result, indent=2))
    return int(bool(result["errors"]) or result["created"] != args.workers
               or result["exit_zero"] != args.workers
               or not result["steps"] or result["steps"][-1]["running"] != args.workers
               or bool(result["remaining_test_containers"]))


if __name__ == "__main__":
    raise SystemExit(main())
