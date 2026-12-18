"""Paired Python-oracle benchmark for PR #281's release gate.

Runs the origin/main Python oracle (src/mcp_lab via `mcp_lab.cli server run`)
over the SAME disposable fixture and operations as bench_matrix.py, and writes
bench_matrix_python.json with p50/p95/p99 latency, throughput, peak RSS, idle
CPU and the 1/4/16 concurrency sweep. bench_matrix.py merges this file into its
`python_comparison` column.

The oracle build supports state schema 10 (the Rust branch uses 12), so the
fixture lets the oracle create+migrate the registry, then populates identical
row counts. The oracle resolves workspace roots and Beads stores differently
than the Rust spike, so the fixture materialises workspace roots, a Dolt-shaped
Beads store with a ready marker, and beads/codebase-memory component stubs.

Usage:
    python bench_matrix_python.py --oracle <origin/main checkout> \
        --venv <python with mcp==2.3.0> [--output bench_matrix_python.json]
"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from time import perf_counter, perf_counter_ns, sleep

from bench_matrix import (CONCURRENCY, CONC_ROUNDS, IDLE_SLEEP, ROUNDS, WARM,
                          GITWS_ID, WS_ID, call, percentiles, proc_cpu_ticks,
                          proc_hwm_kib, proc_rss_kib)
from catalog_parity import stdio

SCHEMA = 10
READY = b"mcp-lab-beads-store-v1"


def _manifest(oracle):
    return json.loads((Path(oracle) / "versions" / "components.lock.json").read_text())


def _comp(manifest, cid):
    c = next(c for c in manifest["components"] if c["id"] == cid)
    return c["version"], c["artifacts"]["linux/amd64"]["sha256"]


def _stub_beads():
    return ("#!/usr/bin/env python3\n"
            "import json,os,sys\n"
            "a=[x for x in sys.argv[1:] if x not in ('--readonly','--sandbox')]\n"
            "store=os.environ['BEADS_DIR']\n"
            "rows=json.load(open(os.path.join(store,'issues.json')))\n"
            "if not a or a[0]=='version':\n"
            "    print('bd 1.3.4'); sys.exit(0)\n"
            "if a[0]=='list':\n"
            "    q=None;lim=len(rows);i=1\n"
            "    while i<len(a):\n"
            "        if a[i]=='--desc-contains': q=a[i+1]; i+=2\n"
            "        elif a[i]=='--limit': lim=int(a[i+1]); i+=2\n"
            "        else: i+=1\n"
            "    if q: rows=[r for r in rows if q.lower() in r['title'].lower() or q.lower() in r['description'].lower()]\n"
            "    print(json.dumps(rows[:lim]))\n"
            "elif a[0]=='search':\n"
            "    q=None;lim=len(rows);i=1\n"
            "    while i<len(a):\n"
            "        if a[i]=='--query': q=a[i+1]; i+=2\n"
            "        elif a[i]=='--limit': lim=int(a[i+1]); i+=2\n"
            "        else: i+=1\n"
            "    if q: rows=[r for r in rows if q.lower() in r['title'].lower() or q.lower() in r['id'].lower() or q.lower() in r['description'].lower()]\n"
            "    print(json.dumps(rows[:lim]))\n"
            "elif a[0]=='show':\n"
            "    tid=a[1]\n"
            "    print(json.dumps(next(x for x in rows if x['id']==tid)))\n"
            "else: print(json.dumps({'ok':True}))\n")


def _stub_cbm():
    return """#!/usr/bin/env python3
import json,os,subprocess,sys
a=sys.argv[1:]
if a and a[0]=='--version':
    print('codebase-memory 0.12.1'); sys.exit(0)
if a[:2]==['config','set']:
    sys.exit(0)
def cov(paths):
    n=len(paths)
    return {'paths':[{'path':p,'requested_path':p,'freshness':'metadata_match','status':'no_recorded_issue'} for p in paths],
            'metadata':{'generation_matches':True,'hash_records_complete':True},
            'path_total':n,'path_returned':n,'path_has_more':False}
def sc_for(name,args):
    if name=='index_repository':
        return {'status':'indexed','project':args.get('project')}
    if name in ('check_index_coverage','search_paths'):
        return cov(args.get('paths',[]))
    if name=='index_status':
        head=subprocess.run(['git','rev-parse','HEAD'],capture_output=True,text=True).stdout.strip()
        return {args.get('project'):True, os.getcwd():True, head:True, 'head_sha':head}
    return {'graph':{'nodes':[],'edges':[]}}
if 'cli' in a and '--json' in a:
    j=a.index('--json'); name=a[j+1]; args=json.loads(a[j+2])
    sc=sc_for(name,args)
    print(json.dumps({'content':[{'type':'text','text':json.dumps(sc)}],'structuredContent':sc,'isError':False})); sys.exit(0)
TOOLS=[{'name':t,'description':t,'inputSchema':{'type':'object'}} for t in
       ('check_index_coverage','index_repository','index_status','search_paths','search_graph','trace_path')]
for line in sys.stdin:
    line=line.strip()
    if not line: continue
    try: msg=json.loads(line)
    except Exception: continue
    m=msg.get('method'); rid=msg.get('id')
    if m=='initialize':
        res={'protocolVersion':'2025-11-25','capabilities':{'tools':{'listChanged':False}},
             'serverInfo':{'name':'codebase-memory-mcp','version':'0.12.1'}}
    elif m=='notifications/initialized':
        continue
    elif m=='tools/list':
        res={'tools':TOOLS}
    elif m=='tools/call':
        p=msg.get('params',{}); sc=sc_for(p.get('name'),p.get('arguments',{}))
        res={'content':[{'type':'text','text':json.dumps(sc)}],'structuredContent':sc,'isError':False}
    else:
        if rid is None: continue
        res={}
    if rid is not None:
        sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':rid,'result':res})+'\\n'); sys.stdout.flush()
"""


def _install(oracle, manifest, cid, exe, stub):
    ver, sha = _comp(manifest, cid)
    t = Path(oracle) / ".state" / "components" / cid / ver / "linux_amd64"
    (t / "bin").mkdir(parents=True, exist_ok=True)
    (t / "bin" / exe).write_text(stub)
    (t / "bin" / exe).chmod(0o700)
    (t / "install.json").write_text(json.dumps({
        "schema_version": 2, "component_id": cid, "version": ver,
        "platform": "linux/amd64", "artifact_sha256": sha, "binary_path": f"bin/{exe}",
        "binary_size_bytes": len(stub.encode()),
        "binary_sha256": hashlib.sha256(stub.encode()).hexdigest()}))
    (Path(oracle) / ".state").chmod(0o700)


@contextmanager
def python_fixture(oracle, venv):
    """Disposable fixture mirroring bench_matrix.matrix_fixture for the oracle."""
    oracle = Path(oracle).resolve()
    manifest = _manifest(oracle)
    tmp = Path(tempfile.mkdtemp(prefix="bench-matrix-py-", dir="/tmp"))
    state, docs = tmp / "registry", tmp / "docs"
    state.mkdir(mode=0o700)
    docs.mkdir(mode=0o700)
    ws_root = tmp / "ws"
    ws_root.mkdir(mode=0o700)
    for i in range(999):
        (ws_root / f"P{i:04d}").mkdir(mode=0o700)
    db = state / "state.sqlite3"
    init_env = {"HOME": str(tmp), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(state),
                "MCP_LAB_ROOT": str(oracle), "PYTHONPATH": str(oracle / "src")}
    subprocess.run([venv, "-m", "mcp_lab.cli", "--root", str(oracle), "workspace", "list"],
                   env=init_env, capture_output=True, check=True)
    with closing(sqlite3.connect(db)) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA
        conn.executemany(
            "INSERT INTO workspaces(id,name,name_key,root_path,created_at) VALUES (?,?,?,?,?)",
            ((f"00000000-0000-4000-8000-{i:012x}", f'P "{i:04d}"', f'p "{i:04d}"',
              str(ws_root / f"P{i:04d}"), "2026-01-01T00:00:00+00:00") for i in range(999)))
        conn.executemany(
            "INSERT INTO workflow_runs(id,status,attempt_id,payload) VALUES (?,?,?,?)",
            ((f"f-{i:08d}", ["queued", "running", "verified", "interrupted"][i % 4], None,
              json.dumps({"workspace_id": WS_ID})) for i in range(200)))
        conn.commit()
    db.chmod(0o600)
    beads = state / "beads" / WS_ID
    beads.mkdir(parents=True, mode=0o700)
    (beads / "config.yaml").write_text("issue-prefix: mcp\n")
    (beads / "embeddeddolt").mkdir(mode=0o700)
    (beads / "issues.json").write_text(json.dumps([
        {"id": f"mcp-{i}", "title": f"fixture task {i}", "status": "open",
         "priority": i % 4, "issue_type": "task", "description": f"body {i}"}
        for i in range(200)]))
    ready = state / f"beads-{WS_ID}.ready"
    ready.write_bytes(READY)
    ready.chmod(0o600)
    env_git = {"HOME": str(tmp), "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "bench",
               "GIT_AUTHOR_EMAIL": "bench@example.invalid", "GIT_COMMITTER_NAME": "bench",
               "GIT_COMMITTER_EMAIL": "bench@example.invalid"}
    gitws = tmp / "gitws"
    gitws.mkdir()
    subprocess.run(["git", "-C", str(gitws), "init", "--quiet"], env=env_git, check=True)
    (gitws / "main.rs").write_text("fn main() {}\n")
    subprocess.run(["git", "-C", str(gitws), "add", "main.rs"], env=env_git, check=True)
    subprocess.run(["git", "-C", str(gitws), "commit", "--quiet", "-m", "fixture"],
                   env=env_git, check=True)
    head = subprocess.run(["git", "-C", str(gitws), "rev-parse", "HEAD"], env=env_git,
                          check=True, capture_output=True).stdout.decode().strip()
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT INTO workspaces(id,name,name_key,root_path,created_at)"
                     " VALUES (?, ?, ?, ?, ?)",
                     (GITWS_ID, "gitws", "gitws", str(gitws), "2026-01-01T00:00:00+00:00"))
        conn.commit()
    for i in range(180):
        (docs / f"R{i:04d}.cſv").write_bytes(b"fixture")
    for i in range(4500):
        (docs / f"R{i:04d}.bin").touch()
    _install(oracle, manifest, "beads", "bd", _stub_beads())
    _install(oracle, manifest, "codebase-memory", "codebase-memory-mcp", _stub_cbm())
    env = {"HOME": str(tmp), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(state),
           "MCP_LAB_ROOT": str(oracle), "PYTHONPATH": str(oracle / "src"),
           "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({"fixture": str(docs)})}
    cmd = [venv, "-m", "mcp_lab.cli", "--root", str(oracle), "server", "run"]
    try:
        yield env, head, tmp, cmd
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def mcp_operation(cmd, env, name, arguments, strict=True):
    """Warm-up, latency rounds, idle CPU, peak RSS and concurrency bursts."""
    with stdio(cmd, env, 60) as (session, _):
        session.initialize("bench-matrix-py")
        session.send("notifications/initialized", {})
        first = session.request("tools/call", call(name, arguments))
        if first.get("isError"):
            raise RuntimeError(f"{name} failed on the Python fixture: {first}")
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


def registry_cli_operation(cmd, env):
    """workspace list CLI: latency, throughput, peak RSS via /proc polling."""
    env = {"HOME": env["HOME"], "PATH": env["PATH"], "MCP_LAB_STATE_DIR": env["MCP_LAB_STATE_DIR"],
           "PYTHONPATH": env["PYTHONPATH"]}
    latencies, started = [], perf_counter()
    peak_kib = [0]
    for _ in range(ROUNDS):
        t0 = perf_counter_ns()
        proc = subprocess.Popen(cmd, env=env, cwd=env["HOME"],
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


def catalog_startup_operation(cmd, env):
    """Fresh process per round: initialize and initialize+tools/list."""
    init_ms, list_ms = [], []
    peak_kib = [0]
    for _ in range(ROUNDS):
        with stdio(cmd, env, 30) as (session, started):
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", required=True, help="origin/main checkout with src/mcp_lab")
    parser.add_argument("--venv", help="python interpreter with mcp==2.3.0 (defaults to sys.executable)")
    parser.add_argument("--output", default=str(Path(__file__).resolve().parent / "bench_matrix_python.json"))
    args = parser.parse_args()
    venv = args.venv or sys.executable
    operations = {}
    with python_fixture(args.oracle, venv) as (env, head, tmp, cmd):
        operations["workspace_list"] = mcp_operation(cmd, env, "workspace_list", {})
        operations["documents_list"] = mcp_operation(cmd, env, "documents_list", {"collection_id": "fixture"})
        operations["dev_queue"] = mcp_operation(cmd, env, "dev_queue", {})
        operations["dev_task_search"] = mcp_operation(
            cmd, env, "dev_task_search", {"workspace_id": WS_ID, "query": "task", "limit": 20})
        operations["codebase_index"] = mcp_operation(
            cmd, env, "codebase_index",
            {"workspace_id": GITWS_ID, "expected_head_sha": head, "coverage_paths": ["main.rs"]},
            strict=False)
        operations["registry_cli"] = registry_cli_operation(
            [venv, "-m", "mcp_lab.cli", "--root", args.oracle, "workspace", "list"], env)
        operations["catalog_startup"] = catalog_startup_operation(cmd, env)
    report = {"oracle": str(Path(args.oracle).resolve()), "python": venv, "rounds": ROUNDS,
              "warmup": WARM, "concurrency_sweep": list(CONCURRENCY),
              "schema_version": SCHEMA,
              "fixture": {"workspaces": 1000, "workflow_runs": 200, "beads_tasks": 200,
                          "document_entries": 179, "ignored_suffixes": 4500},
              "operations": operations}
    out = Path(args.output)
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


if __name__ == "__main__":
    main()