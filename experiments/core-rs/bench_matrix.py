"""Paired benchmark matrix for PR #281's release gate (Rust-only).

The Python oracle (src/mcp_lab) is removed on this branch, so every number
below is an absolute Rust release-build measurement; the Python comparison
column is marked pending. Harness conventions mirror bench_workspace_list.py
and check.py: disposable fixtures under /tmp, catalog_parity.stdio for MCP
sessions, interleave-free warm-up, and percentile summaries via
statistics.quantiles. Operations covered: workspace_list, documents_list,
dev_queue (global candidates), dev_task_search, codebase_index, registry_cli
(workspace list) and catalog startup (initialize + tools/list). Metrics:
p50/p95/p99 latency, throughput ops/s, peak RSS (VmHWM from /proc), idle CPU
(/proc utime+stime delta over a fixed sleep), and a concurrency sweep of
1/4/16 bursts over one stdio connection.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from time import perf_counter, perf_counter_ns, sleep
from catalog_parity import stdio

HERE = Path(__file__).resolve().parent
RUST = HERE / "target/release/mcp-lab-core-spike"
SNAPSHOT = "workspace-snapshot.sqlite3"
SCHEMA = 12
ROUNDS = 40
WARM = 10
CONCURRENCY = (1, 4, 16)
CONC_ROUNDS = 3
IDLE_SLEEP = 0.5
WS_ID = "00000000-0000-4000-8000-000000000000"
GITWS_ID = "00000000-0000-4000-8000-ffffffffffff"


def percentiles(ms):
    if not ms:
        return {"p50_ms": None, "p95_ms": None, "p99_ms": None}
    if len(ms) < 100:
        ordered = sorted(ms)
        def pick(p):
            return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))]
        return {"p50_ms": round(pick(50), 4), "p95_ms": round(pick(95), 4),
                "p99_ms": round(pick(99), 4)}
    q = statistics.quantiles(ms, n=100, method="inclusive")
    return {"p50_ms": round(statistics.median(ms), 4), "p95_ms": round(q[94], 4),
            "p99_ms": round(q[98], 4)}

def proc_rss_kib(pid):
    try:
        status = Path(f"/proc/{pid}/status").read_text()
        return int(status.split("VmRSS:")[1].split()[0])
    except (OSError, IndexError):
        return 0


def proc_hwm_kib(pid):
    status = Path(f"/proc/{pid}/status").read_text()
    return int(status.split("VmHWM:")[1].split()[0])


def proc_cpu_ticks(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
    return int(fields[11]) + int(fields[12])  # utime + stime


def call(name, arguments=None):
    return {"name": name, "arguments": {} if arguments is None else arguments}


@contextmanager
def matrix_fixture():
    """Disposable registry, snapshot, Beads store, git workspace and docs."""
    with tempfile.TemporaryDirectory(prefix="bench-matrix-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        state, spike, docs = base / "registry", base / "spike", base / "docs"
        state.mkdir(mode=0o700)
        spike.mkdir(mode=0o700)
        docs.mkdir(mode=0o700)
        db = state / "state.sqlite3"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(f"PRAGMA user_version = {SCHEMA}")
            conn.execute("CREATE TABLE identity(value TEXT NOT NULL)")
            conn.execute("INSERT INTO identity(value) VALUES ('bench-matrix')")
            conn.execute("CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL,"
                         " name_key TEXT NOT NULL, root_path TEXT NOT NULL, created_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT NOT NULL,"
                         " workspace_id TEXT, repository TEXT, remote TEXT)")
            conn.execute("CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT NOT NULL,"
                         " payload TEXT NOT NULL, error TEXT)")
            conn.execute("CREATE TABLE workflow_events(run_id TEXT NOT NULL, status TEXT NOT NULL,"
                         " sequence INTEGER NOT NULL)")
            # 999 + the gitws row below keeps the total at the 1000-row ceiling.
            conn.executemany(
                "INSERT INTO workspaces(id, name, name_key, root_path, created_at) VALUES (?, ?, ?, ?, ?)",
                ((f"00000000-0000-4000-8000-{i:012x}", f'Проект "{i:04d}"', f'проект "{i:04d}"',
                  f"/private/fixture/Проект {i:04d}", "2026-01-01T00:00:00+00:00") for i in range(999)),
            )
            conn.executemany(
                "INSERT INTO workflow_runs(id, status, payload) VALUES (?, ?, ?)",
                ((f"fixture-{i:08d}", ["queued", "running", "verified", "interrupted"][i % 4],
                  json.dumps({"workspace_id": WS_ID})) for i in range(200)),
            )
            conn.commit()
        db.chmod(0o600)
        # The observer locks a sibling of the registry dir named after it.
        (base / "registry.maintenance.lock").touch()
        (base / "registry.maintenance.lock").chmod(0o600)
        (spike / "beads").mkdir(mode=0o700)
        beads = spike / "beads" / WS_ID
        beads.mkdir(mode=0o700)
        (beads / "config.yaml").write_text("issue-prefix: mcp\n")
        (beads / "issues.json").write_text(json.dumps([
            {"id": f"mcp-{i}", "title": f"fixture task {i}", "status": "open",
             "priority": i % 4, "issue_type": "task", "description": f"body {i}"}
            for i in range(200)]))
        # Clean git workspace for codebase_index.
        env_git = {"HOME": str(base), "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "bench",
                   "GIT_AUTHOR_EMAIL": "bench@example.invalid", "GIT_COMMITTER_NAME": "bench",
                   "GIT_COMMITTER_EMAIL": "bench@example.invalid"}
        gitws = spike / "gitws"
        gitws.mkdir()
        subprocess.run(["git", "-C", str(gitws), "init", "--quiet"], env=env_git, check=True)
        (gitws / "main.rs").write_text("fn main() {}\n")
        subprocess.run(["git", "-C", str(gitws), "add", "main.rs"], env=env_git, check=True)
        r = subprocess.run(["git", "-C", str(gitws), "commit", "--quiet", "-m", "fixture"],
                           env=env_git, capture_output=True)
        if r.returncode != 0:
            raise RuntimeError(f"git commit failed: {r.stderr.decode()}")
        head = subprocess.run(["git", "-C", str(gitws), "rev-parse", "HEAD"], env=env_git,
                              check=True, capture_output=True).stdout.decode().strip()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("INSERT INTO workspaces(id, name, name_key, root_path, created_at)"
                         " VALUES (?, ?, ?, ?, ?)",
                         (GITWS_ID, "gitws", "gitws", str(gitws), "2026-01-01T00:00:00+00:00"))
            conn.commit()
        # Snapshot and writable registry must include the gitws workspace row.
        shutil.copyfile(db, spike / SNAPSHOT)
        (spike / SNAPSHOT).chmod(0o600)
        # codebase_index is a FixtureWrite tool: provide the writable registry too.
        shutil.copyfile(db, spike / "workspace-fixture-write.sqlite3")
        (spike / "workspace-fixture-write.sqlite3").chmod(0o600)
        # Codebase Memory stub so codebase_index runs hermetically without network.
        manifest = json.loads((HERE.parents[1] / "versions" / "components.lock.json").read_text())
        comp = next(c for c in manifest["components"] if c["id"] == "codebase-memory")
        version = comp["version"]
        sha = comp["artifacts"]["linux/amd64"]["sha256"]
        (spike / "versions").mkdir(mode=0o700)
        (spike / "versions" / "components.lock.json").write_text(json.dumps(manifest))
        target = spike / ".state" / "components" / "codebase-memory" / version / "linux_amd64"
        (target / "bin").mkdir(parents=True, mode=0o700)
        (spike / ".state" / "codebase-memory" / "receipts").mkdir(parents=True, mode=0o700)
        stub_text = (
            "#!/usr/bin/env python3\n"
            "import json, os, subprocess, sys\n"
            "tool, payload = sys.argv[5], json.loads(sys.argv[6])\n"
            "if tool == 'index_repository':\n"
            "    print(json.dumps({'status': 'indexed', 'project': payload['name']}))\n"
            "elif tool == 'index_status':\n"
            "    head = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()\n"
            "    print(json.dumps({'project': payload['project'], 'path': os.getcwd(), 'head': head}))\n"
            "else:\n"
            "    n = len(payload['paths'])\n"
            "    print(json.dumps({'paths': [{'path': p, 'requested_path': p, 'freshness': 'metadata_match',"
            " 'status': 'no_recorded_issue'} for p in payload['paths']], 'metadata':"
            " {'generation_matches': True, 'hash_records_complete': True}, 'path_total': n,"
            " 'path_returned': n, 'path_has_more': False}))\n")
        (target / "bin" / "codebase-memory-mcp").write_text(stub_text)
        (target / "bin" / "codebase-memory-mcp").chmod(0o700)
        (target / "install.json").write_text(json.dumps({
            "schema_version": 2, "component_id": "codebase-memory", "version": version,
            "platform": "linux/amd64", "artifact_sha256": sha,
            "binary_path": "bin/codebase-memory-mcp",
            "binary_sha256": hashlib.sha256(stub_text.encode()).hexdigest()}))
        # Synthetic documents collection.
        for i in range(180):
            (docs / f"Résumé-{i:04d}.cſv").write_bytes(b"fixture")
        for i in range(4500):
            (docs / f"Résumé-{i:04d}.bin").touch()
        (docs / "paſsword.txt").write_bytes(b"synthetic blocked")
        (docs / "alias.txt").symlink_to(docs / "Résumé-0000.cſv")
        os.link(docs / "Résumé-0179.cſv", docs / "hardlink.txt")
        env = {"HOME": str(base), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(state),
               "MCP_LAB_SPIKE_DIR": str(spike), "MCP_LAB_SPIKE_WRITABLE": "1",
               "MCP_LAB_SPIKE_QUEUE": "1",
               "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({"fixture": str(docs)})}
        yield env, head


def mcp_operation(env, name, arguments, strict=True):
    """Warm-up, latency rounds, idle CPU, peak RSS and concurrency bursts."""
    with stdio([RUST], env, 60) as (session, _):
        session.initialize("bench-matrix")
        session.send("notifications/initialized", {})
        first = session.request("tools/call", call(name, arguments))
        if first.get("isError"):
            raise RuntimeError(f"{name} failed on the Rust fixture: {first}")
        for _ in range(WARM):
            session.request("tools/call", call(name, arguments))
        idle_ticks = proc_cpu_ticks(session.process.pid)
        idle_started = perf_counter()
        sleep(IDLE_SLEEP)
        idle_cpu_pct = (proc_cpu_ticks(session.process.pid) - idle_ticks) / 100 / (perf_counter() - idle_started) * 100
        latencies, started = [], perf_counter()
        for _ in range(ROUNDS):
            t0 = perf_counter_ns()
            session.request("tools/call", call(name, arguments))
            latencies.append((perf_counter_ns() - t0) / 1e6)
        elapsed = perf_counter() - started
        peak_rss_kib = proc_hwm_kib(session.process.pid)
        bursts = {}
        for count in CONCURRENCY:
            values, burst_elapsed = [], 0.0
            for _ in range(CONC_ROUNDS):
                params = call(name, arguments)
                ids = range(session.seq + 1, session.seq + count + 1)
                session.seq += count
                pending = set(ids)

                def send():
                    for request_id in ids:
                        session.send("tools/call", params, id=request_id)

                writer = threading.Thread(target=send, daemon=True)
                t0 = perf_counter()
                writer.start()
                while pending:
                    message = session.read()
                    if message is None:
                        raise RuntimeError("server closed during concurrent burst")
                    if "method" in message:
                        session.notice(message)
                        continue
                    request_id = message.get("id")
                    if type(request_id) is not int or request_id not in pending:
                        raise RuntimeError("unexpected concurrent response ID")
                    if strict and message.get("result") != first:
                        raise RuntimeError("concurrent result differs from the warm read")
                    pending.remove(request_id)
                    values.append((perf_counter() - t0) * 1000)
                writer.join(timeout=5)
                burst_elapsed += perf_counter() - t0
            bursts[str(count)] = {"n": len(values),
                                  "requests_per_second": round(len(values) * 1000 / burst_elapsed, 2),
                                  **percentiles(values)}
    return {"latency_ms": percentiles(latencies), "rounds": ROUNDS,
            "throughput_ops_per_s": round(ROUNDS / elapsed, 2),
            "peak_rss_kib": peak_rss_kib, "idle_cpu_pct": round(idle_cpu_pct, 3),
            "concurrency": bursts}


def registry_cli_operation(env):
    """workspace list CLI: latency, throughput, peak RSS via /proc polling."""
    # The CLI registry reader rejects any MCP_LAB_SPIKE_* fixture setting.
    env = {"HOME": env["HOME"], "PATH": env["PATH"], "MCP_LAB_STATE_DIR": env["MCP_LAB_STATE_DIR"]}
    latencies, started = [], perf_counter()
    peak_kib = [0]
    for _ in range(ROUNDS):
        t0 = perf_counter_ns()
        proc = subprocess.Popen([RUST, "workspace", "list"], env=env, cwd=env["HOME"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        chunks = []
        drainer = threading.Thread(target=lambda: chunks.append(proc.stdout.read()), daemon=True)
        drainer.start()
        while proc.poll() is None:
            peak_kib.append(proc_rss_kib(proc.pid))
            sleep(0.0005)
        drainer.join(timeout=5)
        stdout = b"".join(chunks)
        latencies.append((perf_counter_ns() - t0) / 1e6)
        if proc.returncode != 0:
            raise RuntimeError(f"registry_cli failed: {proc.stderr.read()!r}")
    elapsed = perf_counter() - started
    if len(json.loads(stdout)) != 1000:
        raise RuntimeError("registry_cli output did not match the fixture")
    return {"latency_ms": percentiles(latencies), "rounds": ROUNDS,
            "throughput_ops_per_s": round(ROUNDS / elapsed, 2),
            "peak_rss_kib": max(peak_kib), "idle_cpu_pct": None, "concurrency": None}
    return {"latency_ms": percentiles(latencies), "rounds": ROUNDS,
            "throughput_ops_per_s": round(ROUNDS / elapsed, 2),
            "peak_rss_kib": max(peak_kib), "idle_cpu_pct": None, "concurrency": None}


def catalog_startup_operation(env):
    """Fresh process per round: initialize and initialize+tools/list."""
    init_ms, list_ms = [], []
    peak_kib = [0]
    for _ in range(ROUNDS):
        with stdio([RUST], env, 30) as (session, started):
            session.initialize("catalog-startup")
            init_ms.append((perf_counter_ns() - started) / 1e6)
            session.send("notifications/initialized", {})
            tools = session.list_tools()
            list_ms.append((perf_counter_ns() - started) / 1e6)
            peak_kib.append(proc_hwm_kib(session.process.pid))
    if len(tools) != 89:
        raise RuntimeError(f"catalog advertises {len(tools)} tools, expected 89")
    return {"initialize_ms": percentiles(init_ms), "initialize_and_list_ms": percentiles(list_ms),
            "rounds": ROUNDS, "tools": len(tools), "peak_rss_kib": max(peak_kib),
            "idle_cpu_pct": None, "concurrency": None}


def _paired(rust_ops, py_ops):
    """Per-op Rust-vs-Python p50/p95/p99/throughput/RSS and Rust p50 speedup."""
    paired = {}
    for name, rust in rust_ops.items():
        py = py_ops.get(name)
        if py is None:
            paired[name] = {"rust": rust, "python": None}
            continue
        if name == "catalog_startup":
            paired[name] = {
                "rust": {"initialize_p50_ms": rust["initialize_ms"]["p50_ms"],
                         "initialize_and_list_p50_ms": rust["initialize_and_list_ms"]["p50_ms"],
                         "peak_rss_kib": rust["peak_rss_kib"]},
                "python": {"initialize_p50_ms": py["initialize_ms"]["p50_ms"],
                           "initialize_and_list_p50_ms": py["initialize_and_list_ms"]["p50_ms"],
                           "peak_rss_kib": py["peak_rss_kib"]},
            }
            continue
        rl, pl = rust["latency_ms"], py["latency_ms"]
        paired[name] = {
            "rust": {"p50_ms": rl["p50_ms"], "p95_ms": rl["p95_ms"], "p99_ms": rl["p99_ms"],
                     "throughput_ops_per_s": rust["throughput_ops_per_s"],
                     "peak_rss_kib": rust["peak_rss_kib"]},
            "python": {"p50_ms": pl["p50_ms"], "p95_ms": pl["p95_ms"], "p99_ms": pl["p99_ms"],
                       "throughput_ops_per_s": py["throughput_ops_per_s"],
                       "peak_rss_kib": py["peak_rss_kib"]},
            "rust_speedup_p50": round(rl["p50_ms"] / pl["p50_ms"], 2) if pl["p50_ms"] else None,
        }
    return paired


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--merge-python", action="store_true",
        help="merge an existing bench_matrix_python.json into bench_matrix.json without re-running Rust")
    args = parser.parse_args()
    py_path = HERE / "bench_matrix_python.json"
    if args.merge_python:
        base = json.loads((HERE / "bench_matrix.json").read_text())
        py = json.loads(py_path.read_text())
        base["python_comparison"] = {
            "status": "measured", "python": py["operations"],
            "paired": _paired(base["operations"], py["operations"])}
        out = HERE / "bench_matrix.json"
        out.write_text(json.dumps(base, indent=2, ensure_ascii=False) + "\n")
        print(f"merged python comparison into {out}")
        return
    if not RUST.exists():
        raise SystemExit(f"missing Rust binary: {RUST} (run cargo +1.99.1 build --release --locked)")
    operations = {}
    with matrix_fixture() as (env, head):
        operations["workspace_list"] = mcp_operation(env, "workspace_list", {})
        operations["documents_list"] = mcp_operation(env, "documents_list", {"collection_id": "fixture"})
        operations["dev_queue"] = mcp_operation(env, "dev_queue", {})
        operations["dev_task_search"] = mcp_operation(env, "dev_task_search",
                                                      {"workspace_id": WS_ID, "query": "task", "limit": 20})
        # codebase_index stamps a fresh indexed_at per call, so concurrency
        # bursts are checked for success only, not byte equality.
        operations["codebase_index"] = mcp_operation(
            env, "codebase_index",
            {"workspace_id": GITWS_ID, "expected_head_sha": head, "coverage_paths": ["main.rs"]},
            strict=False)
        operations["registry_cli"] = registry_cli_operation(env)
        operations["catalog_startup"] = catalog_startup_operation(env)
    if py_path.exists():
        py = json.loads(py_path.read_text())
        comparison = {"status": "measured", "python": py["operations"],
                      "paired": _paired(operations, py["operations"])}
    else:
        comparison = "pending: run bench_matrix_python.py to fill the Python column"
    report = {
        "binary": str(RUST), "rounds": ROUNDS, "warmup": WARM,
        "concurrency_sweep": list(CONCURRENCY), "fixture": {
            "workspaces": 1000, "workflow_runs": 200, "beads_tasks": 200,
            "document_entries": 179, "ignored_suffixes": 4500},
        "python_comparison": comparison,
        "operations": operations,
    }
    out = HERE / "bench_matrix.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {out}")
    for name, stats in operations.items():
        if "latency_ms" in stats:
            lat = stats["latency_ms"]
            print(f"{name:16s} p50={lat['p50_ms']:>8} p95={lat['p95_ms']:>8} "
                  f"p99={lat['p99_ms']:>8} ms  thr={stats['throughput_ops_per_s']:>8} ops/s  "
                  f"rss={stats['peak_rss_kib']} KiB  idle_cpu={stats['idle_cpu_pct']}%")
        elif name == "catalog_startup":
            print(f"{name:16s} init p50={stats['initialize_ms']['p50_ms']} ms  "
                  f"init+list p50={stats['initialize_and_list_ms']['p50_ms']} ms  "
                  f"rss={stats['peak_rss_kib']} KiB")
        else:
            print(f"{name:16s} {stats}")


if __name__ == "__main__":
    main()