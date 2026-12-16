"""Real Python stdio vs test-only Rust v10 run projections; no live services."""

import base64
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from catalog_parity import PROFILES
from check import CORE, SNAPSHOT, git, server
from check_project_catalog import call, repo_at
from mcp_lab import run_store
from mcp_lab.state import list_workspaces, maintenance_lock, register_workspace
from native_test_binary import native_test_binary

BLOCKED, PENDING, VERIFIED, TERMINAL, FAILED, OTHER, LEGACY = [c * 32 for c in "abcd126"]
MODEL_FIELDS = ("run_id", "status", "task_id", "review_decision", "review_verified_tree")
BAD_SCOPE = "queue cursor does not match this workspace and HEAD"
STALE = "queue changed since the cursor was issued; restart paging"
BAD_CURSOR = "invalid queue cursor"
UNKNOWN = "unknown or unavailable registered workspace"
WITH_FIXTURE_GIT = False
LEDGER_FIELDS = ("counts", "failure_counts", "queued", "running", "recent_runs")
PRIVATE_LEDGER_FIELD = "fixture-private-payload-do-not-project"


def cursor_from_wire(token):
    return json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))) if token else None


def cursor_to_wire(value):
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")


def state_env(home, database_dir):
    return {"HOME": str(home), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(database_dir),
            "PYTHONDONTWRITEBYTECODE": "1",
            "MCP_LAB_VENV": "/home/admin/.local/share/mcp-lab/venv/core-rs-3830491549"}


def snapshot(database, destination):
    for suffix in ("-wal", "-shm", "-journal"):
        if Path(f"{database}{suffix}").exists():
            raise AssertionError("snapshot source is not closed")
    destination.mkdir(mode=0o700)
    path = destination / SNAPSHOT
    shutil.copyfile(database, path)
    path.chmod(0o600)
    return path


def native_fixture_test(root, test, *, binary):
    decoy = root / "must-not-open"
    env = {"HOME": str(root), "PATH": os.defpath, "MCP_LAB_WORKFLOW_FIXTURE": str(root),
           "MCP_LAB_STATE_DIR": str(decoy)}
    result = subprocess.run(
        [binary, "--ignored", "--exact", f"workflow_contract::{test}", "--nocapture"],
        env=env, capture_output=True, text=True, timeout=60,
    )
    if result.returncode or "1 passed" not in result.stdout:
        raise AssertionError(result.stdout + result.stderr)
    if decoy.exists():
        raise AssertionError("native reader opened a registry outside its snapshots")
    cursors = {}
    for line in result.stdout.splitlines():
        if line.startswith("QUEUE_CURSOR "):
            _, label, cursor = line.split()
            cursors[label] = cursor
        elif line.startswith("QUEUE_PLAN "):
            print(line)
    return cursors


def native_queue(root, binary, requests, *, plan_workspace=None):
    if not WITH_FIXTURE_GIT:
        return None
    (root / "queue.json").write_text(json.dumps({"requests": requests, "plan_workspace": plan_workspace}))
    return native_fixture_test(root, "matches_actual_scoped_queue", binary=binary)


def add_foreign_history(database, workspace):
    """Grow the unrelated workspace only, using the existing v10 tables."""
    ids = [f"{number:032x}" for number in range(1, 2001)]
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executemany("INSERT INTO workflow_runs(id,status,payload) VALUES (?,'verified',?)", (
            (run_id, json.dumps({"id": run_id, "status": "verified", "workspace_id": workspace,
                                 "base_commit": "b" * 40, "attempts": [{"verified_tree": "e" * 40}]}))
            for run_id in ids
        ))
        conn.executemany("INSERT INTO workflow_events(run_id,status) VALUES (?,'verified')",
                         ((run_id,) for run_id in ids for _ in range(12)))
        conn.execute("ANALYZE")


@contextmanager
def workflow_fixture(*, checkout_inside_registry=False):
    with tempfile.TemporaryDirectory(prefix="core-spike-workflow-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source = base / "python-state"
        checkout_root = source if checkout_inside_registry else base
        if checkout_inside_registry:
            source.mkdir(mode=0o700)
        checkout, other = checkout_root / "primary", checkout_root / "secondary"
        head = repo_at(base, checkout)
        # Match HEAD across two distinct workspace IDs: a cross-workspace
        # rejection must not get a free pass from a different commit.
        git(base, base, "clone", "--local", "--no-hardlinks", "--quiet", "--", checkout, other)
        other_head = head
        alt_base = "1" * 40 if head != "1" * 40 else "2" * 40
        verified_tree = "e" * 40
        env = state_env(base, source)
        with patch.dict(os.environ, env):
            first = register_workspace("Synthetic workflow", checkout)
            second = register_workspace("Synthetic other workflow", other)
            blocked = {"id": BLOCKED, "workspace_id": first.id, "status": "queued", "attempts": [],
                       "worker_image": "fixture-only", "base_commit": head, "beads_task": "fixture-blocked",
                       "dispatch_wait": {"reason": "beads_not_ready", "retry_after": int(time.time()) + 600}}
            pending = {"id": PENDING, "workspace_id": first.id, "status": "awaiting_candidate", "attempts": [],
                       "base_commit": head, "beads_task": "fixture-pending",
                       "checkpoint": {"revision": 3, "saved_at": 1797405585,
                                      "sha256": "9" * 64, "progress": "private fixture checkpoint"}}
            verified = {"id": VERIFIED, "workspace_id": first.id, "status": "verified",
                        "base_commit": head, "beads_task": "fixture-verified", "beads_attempt": "fixture-private-token",
                        "beads_principal": "fixture-owner",
                        "review": {"decision": "approved", "verified_tree": verified_tree},
                        "delivery": {"tree": verified_tree, "base_commit": head},
                        "attempts": [{"id": "8" * 32, "verified_tree": verified_tree, "status": "verified"}]}
            terminal = {"id": TERMINAL, "workspace_id": first.id, "status": "cancelled", "attempts": [],
                        "base_commit": head, "beads_task": "fixture-cancelled"}
            failed = {"id": FAILED, "workspace_id": first.id, "status": "failed", "base_commit": alt_base,
                      "beads_task": "fixture-failed",
                      "attempts": [{"id": "7" * 32, "status": "failed", "check_exit_code": 2,
                                    "directory": str(source / "runs" / FAILED / "attempt-1")}]}
            unrelated = {"id": OTHER, "workspace_id": second.id, "status": "queued", "attempts": [],
                         "base_commit": other_head, "beads_task": "fixture-unrelated", "worker_image": "fixture-only"}
            attempt = Path(failed["attempts"][0]["directory"])
            attempt.mkdir(mode=0o700, parents=True)
            (attempt / "check.stderr.txt").write_text(
                "private fixture log\n"
                "test result: FAILED. 2 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out\n"
            )
            # No Beads task on these extra receipts: only the candidate page
            # changes. Retained status history also has a formerly verified row.
            def candidate(suffix, base_sha, tree, **receipt):
                return {"id": suffix * 32, "workspace_id": first.id, "status": "verified",
                        "base_commit": base_sha, "attempts": [{"verified_tree": tree}], **receipt}

            opposed = candidate("e", head, verified_tree,
                                review={"decision": "rejected"},
                                delivery={"pull_request": {"url": "https://example.invalid/fixture-pr"}})
            published = candidate("3", alt_base, "3" * 40,
                                  local_publication={"status": "published", "branch": "synthetic",
                                                     "commit_sha": "4" * 40, "tree_sha": "3" * 40,
                                                     "attempt_id": "ce" * 16})
            mismatch = candidate("4", head, "4" * 40, review={"decision": "approved", "verified_tree": "5" * 40})
            bad_oid = candidate("7", head, "E" * 40)
            former = candidate("5", head, "5" * 40)
            for run in (blocked, pending, verified, terminal, failed, unrelated, opposed, published, mismatch, bad_oid, former):
                run_store.save(run)
            former = former | {"status": "cancelled"}
            run_store.save(former)
            if (run_store.ready_status(BLOCKED), run_store.ready_status(OTHER)) != (None, "queued"):
                raise AssertionError("fixture blocked run is unexpectedly ready")
            receipt = next(item for item in run_store.recent_runs(10) if item["id"] == VERIFIED)
            if receipt["delivery_status"] != "pending":
                raise AssertionError("fixture falsely appears published")
        database = source / "state.sqlite3"
        yield base, env, database, checkout, first.id, second.id, head, terminal, former


def seed_global_ledger(database):
    """Populate canonical v10 receipts, including ones with no transition event."""
    failed = [
        ("resource_impossible", "resource request is impossible: fixture", {"error": "inside memory budget"}),
        ("resource_impossible", None, {"error": "resource_impossible: fixture"}),
        ("interruption_limit", "attempt limit reached after interruption", {"error": "inside pids budget"}),
        ("ownership_lost", None, {"error": "the task ownership was transferred during verification"}),
        ("verification_failed", None, {"error": "verification exited with status 2", "check_exit_code": 2}),
        ("unknown", None, {"error": "verification exited with status 2", "check_exit_code": "2"}),
        ("unknown", None, {"error": "verification exited with status 0", "check_exit_code": 0}),
        ("resource_pids", None, {"error": "exceeds the pids budget"}),
        ("resource_memory", None, {"error": "exceeds the memory budget"}),
        ("resource_cpu", None, {"error": "CPU reserve exceeds resource budget"}),
        ("patch_corrupt", None, {"error": "git apply failed: corrupt patch"}),
        ("patch_conflict", None, {"error": "git apply failed: patch does not apply"}),
        ("git_ownership", None, {"error": "git fetch failed: dubious ownership"}),
        ("input_scope", None, {"error": "input file escapes the execution root"}),
        ("workspace_mismatch", None, {"error": "checkout does not belong to the registered workspace"}),
    ]
    categories = {}
    receipts = []
    for category, error, attempt in failed:
        categories[category] = categories.get(category, 0) + 1
        receipts.append({"status": "failed", "error": error, "attempts": [attempt]})
    publication = {"status": "published", "branch": "synthetic", "commit_sha": "1" * 40,
                   "tree_sha": "2" * 40, "attempt_id": "3" * 32}
    receipts.extend((
        {"status": "verified", "local_publication": publication, "attempts": []},
        {"status": "verified", "delivery": {}, "local_publication": publication, "attempts": [{}],
         "workspace_id": "c" * 36, "project_id": "d" * 36, "beads_task": "fixture",
         "spec_change": "fixture-change"},
        {"status": "verified", "delivery": {"pull_request": "https://example.invalid/pr"}},
        {"status": "verified", "delivery": {"pull_request": {"url": "https://example.invalid/pr"}}},
        {"status": "verified", "local_publication": {key: value for key, value in publication.items() if key != "attempt_id"}},
        {"status": "running", "beads_task": None, "spec_change": None},
        {"status": "queued", "attempts": []},
        {"status": "cancelled"},
    ))
    with closing(sqlite3.connect(database)) as conn, conn:
        for i, receipt in enumerate(receipts, 1):
            run_id = f"{i:032x}"
            receipt.update(id=run_id, input={"private": PRIVATE_LEDGER_FIELD})
            conn.execute("INSERT INTO workflow_runs(id,status,payload) VALUES (?,?,?)",
                         (run_id, receipt["status"], json.dumps(receipt)))
        verified = [x["id"] for x in receipts if x["status"] == "verified"]
        events = [verified[0], verified[1], verified[0], verified[2], verified[1]]
        conn.executemany("INSERT INTO workflow_events(run_id,status) VALUES (?,'verified')",
                         ((run_id,) for run_id in events))
    return receipts, verified, categories


class WorkflowContract(unittest.TestCase):
    def checked(self, session, tool, args):
        value = call(session, tool, args)
        self.assertFalse(value["isError"], (tool, args, value))
        return value["structuredContent"]

    def refusal(self, session, tool, args, text):
        value = call(session, tool, args)
        self.assertTrue(value["isError"])
        self.assertIn(text, value["content"][0]["text"])

    def test_restricted_legacy_reads_are_nonmutating_and_full_imports_once(self):
        with tempfile.TemporaryDirectory(prefix="core-spike-legacy-profile-", dir="/tmp") as tmp:
            base = Path(tmp).resolve()
            source = base / "legacy-state"
            env = state_env(base, source)
            with patch.dict(os.environ, env):
                self.assertEqual(list_workspaces(), [])
            database = source / "state.sqlite3"
            runs = source / "runs"
            runs.mkdir(mode=0o700, exist_ok=True)
            legacy = runs / LEGACY
            legacy.mkdir(mode=0o700)
            receipt = legacy / "run.json"
            raw = json.dumps({"id": LEGACY, "status": "cancelled", "attempts": []}).encode()
            receipt.write_bytes(raw)
            legacy.chmod(0o500)  # Owner-private, but full lookup would repair it to 0700.

            def ledger():
                with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
                    return (db.execute("SELECT id, status FROM workflow_runs").fetchall(),
                            db.execute("SELECT run_id, status FROM workflow_events").fetchall())

            def footprint():
                # Include directory entries, mode, mtime and ctime so transient
                # journal/lock creation or permission repair cannot pass just
                # because the final SQLite bytes happen to match. Ignore atime.
                paths = [base, *sorted(base.rglob("*"))]
                entries = []
                for path in paths:
                    st = path.lstat()
                    entries.append((str(path.relative_to(base)), st.st_mode, st.st_mtime_ns, st.st_ctime_ns))
                return entries, database.read_bytes(), receipt.read_bytes()

            before = footprint()
            self.assertEqual(ledger(), ([], []))
            missing = "5" * 32
            absent_state = base / "uninitialized-state"
            for profile in ("read_only", "project_management"):
                with self.subTest(profile=profile):
                    command = [*CORE, *PROFILES[profile]]
                    with server("core", env, command, stderr=subprocess.DEVNULL) as (session, _):
                        for tool, field in (("dev_results", "run_id"), ("dev_context", "target")):
                            self.assertEqual(self.checked(session, tool, {field: LEGACY})["status"], "cancelled")
                            self.refusal(session, tool, {field: missing}, "unknown local run")
                    with server("core", state_env(base, absent_state), command,
                                stderr=subprocess.DEVNULL) as (session, _):
                        self.refusal(session, "dev_results", {"run_id": LEGACY}, "unknown local run")
                    self.assertFalse(absent_state.exists())
                    self.assertFalse((runs / missing).exists())
                    self.assertEqual(ledger(), ([], []))
                    self.assertEqual(footprint(), before)

            full = [*CORE, *PROFILES["full"]]
            with server("core", env, full, stderr=subprocess.DEVNULL) as (session, _):
                self.assertEqual(self.checked(session, "dev_results", {"run_id": LEGACY})["status"], "cancelled")
            recorded = ([(LEGACY, "cancelled")], [(LEGACY, "cancelled")])
            self.assertEqual(ledger(), recorded)
            self.assertEqual(receipt.read_bytes(), raw)
            imported = database.read_bytes()

            # A fresh full session must find the stored run even after the
            # fixture's legacy input is moved aside by this test, not reimport it.
            receipt.rename(legacy / "retained-by-test.json")
            with server("core", env, full, stderr=subprocess.DEVNULL) as (session, _):
                self.assertEqual(self.checked(session, "dev_context", {"target": LEGACY})["status"], "cancelled")
            self.assertEqual(ledger(), recorded)
            self.assertEqual(database.read_bytes(), imported)

    def test_global_ledger_matches_actual_stdio_without_legacy_import(self):
        with tempfile.TemporaryDirectory(prefix="core-spike-global-", dir="/tmp") as tmp:
            base = Path(tmp)
            source = base / "existing-state"
            env = state_env(base, source)
            database = source / "state.sqlite3"
            with patch.dict(os.environ, env):
                self.assertEqual(list_workspaces(), [])
            legacy = source / "runs" / LEGACY
            legacy.mkdir(parents=True, mode=0o700)
            raw = legacy / "run.json"
            raw.write_text(json.dumps({"id": LEGACY, "status": "cancelled", "attempts": [],
                                       "input": PRIVATE_LEDGER_FIELD}))
            legacy.chmod(0o500)

            def footprint():
                paths = [source, *sorted(source.rglob("*")), source.with_name(source.name + ".maintenance.lock")]
                return (database.read_bytes(), raw.read_bytes(),
                        [(item, item.stat().st_mode, item.stat().st_ctime_ns, item.stat().st_mtime_ns) for item in paths])

            cases = []
            snapshots = []

            def project(value):
                # The actual Python Core still probes the scratch directory and
                # its own environment. This slice doesn't synthesize Rust capacity.
                self.assertIsNone(value["broker_capacity"])
                self.assertEqual(value["worker_capacity"], value["host_resource_slots"])
                self.assertEqual(value["effective_worker_capacity"], value["host_resource_slots"])
                result = {key: value[key] for key in LEDGER_FIELDS}
                self.assertNotIn(PRIVATE_LEDGER_FIELD, json.dumps(result))
                self.assertNotIn(LEGACY, json.dumps(result))
                return result

            def capture(name):
                snap = snapshot(database, base / name)
                snapshots.append((snap, snap.read_bytes()))
                before = footprint()
                reference = None
                for profile, flags in PROFILES.items():
                    with self.subTest(fixture=name, profile=profile), server("core", env, [*CORE, *flags], stderr=subprocess.DEVNULL) as (session, _):
                        answer = project(self.checked(session, "dev_queue", {}))
                        if reference is None:
                            reference = answer
                        self.assertEqual(answer, reference)
                        if name == "empty" and profile == "read_only":
                            self.assertEqual(project(self.checked(session, "dev_queue", {"limit": 20})), answer)
                            for invalid in (True, 20.0, "20", None, 0, 101):
                                self.assertTrue(call(session, "dev_queue", {"limit": invalid})["isError"], invalid)
                            self.refusal(session, "dev_queue", {"limit": 19}, "cursor and limit require workspace_id")
                            self.refusal(session, "dev_queue", {"cursor": ""}, "cursor and limit require workspace_id")
                            with patch.dict(os.environ, env), maintenance_lock(exclusive=True):
                                self.refusal(session, "dev_queue", {}, "state is busy")
                    self.assertEqual(footprint(), before)
                cases.append({"fixture": name, "expected": reference})
                return reference

            empty = capture("empty")
            self.assertEqual(empty, {"counts": {}, "failure_counts": {}, "queued": 0, "running": 0, "recent_runs": []})
            receipts, verified, categories = seed_global_ledger(database)
            ids = [row["id"] for row in receipts]
            fallback = capture("fallback")
            self.assertEqual(fallback["counts"], {"failed": 15, "verified": 5, "running": 1, "queued": 1, "cancelled": 1})
            self.assertEqual(fallback["failure_counts"], categories)
            self.assertEqual((fallback["queued"], fallback["running"]), (1, 1))
            newer = [verified[1], verified[2], verified[0]]
            expected_ids = (newer + [i for i in reversed(ids) if i not in newer])[:10]
            self.assertEqual([row["id"] for row in fallback["recent_runs"]], expected_ids)
            fields = {r["id"]: r for r in fallback["recent_runs"]}
            self.assertEqual([fields[i].get("delivery_status") for i in verified],
                             ["published", "pending", "published", "published", None])
            self.assertEqual(fields[verified[1]]["beads_task"], "fixture")
            self.assertEqual(fields[verified[1]]["spec_change"], "fixture-change")
            self.assertIsNone(fields[verified[2]]["attempts"])
            self.assertIsNone(fields[verified[2]]["project_id"])
            self.assertNotIn("beads_task", fields[ids[-3]])
            self.assertNotIn("spec_change", fields[ids[-3]])

            with closing(sqlite3.connect(database)) as conn, conn:
                bulk_ids = ids[:12]
                # Duplicate the latest events, then place an older id last:
                # creation order and event order now disagree.
                order = bulk_ids + [bulk_ids[-1], bulk_ids[-2], bulk_ids[-1], bulk_ids[0]]
                conn.executemany("INSERT INTO workflow_events(run_id,status) VALUES (?,'failed')",
                                 ((run_id,) for run_id in order))
            dense = capture("dense")
            self.assertEqual(dense["counts"], fallback["counts"])
            self.assertEqual(dense["failure_counts"], fallback["failure_counts"])
            self.assertEqual([row["id"] for row in dense["recent_runs"]], list(dict.fromkeys(reversed(order)))[:10])

            for name in ("busy", "old", "missing", "unsafe-mode", "linked-db", "sidecar"):
                (base / name).mkdir(mode=0o700)
            safe_db = base / "dense" / SNAPSHOT
            for name in ("old", "unsafe-mode", "sidecar"):
                path = base / name / SNAPSHOT
                shutil.copyfile(safe_db, path)
                path.chmod(0o600)
            with closing(sqlite3.connect(base / "old" / SNAPSHOT)) as db:
                db.execute("PRAGMA user_version=9")
            (base / "unsafe-mode" / SNAPSHOT).chmod(0o660)
            (base / "linked-db" / SNAPSHOT).symlink_to(safe_db)
            (base / "sidecar" / f"{SNAPSHOT}-wal").touch(mode=0o600)
            locked_db = base / "busy" / "workspace-fixture-write.sqlite3"
            shutil.copyfile(safe_db, locked_db)
            locked_db.chmod(0o600)
            cases.extend({"fixture": name, "failure": failure} for name, failure in (
                ("missing", "missing"), ("old", "wrong_schema"), ("unsafe_mode", "unsafe"),
                ("linked_db", "unsafe"), ("sidecar", "unsafe"), ("busy", "busy"),
            ))
            cases.append({"fixture": "empty", "failure": "deadline", "expired": True})
            (base / "ledger.json").write_text(json.dumps(cases))
            binary = native_test_binary()
            unchanged = locked_db.read_bytes()
            with closing(sqlite3.connect(locked_db, isolation_level=None)) as lock:
                lock.execute("BEGIN EXCLUSIVE")
                native_fixture_test(base, "matches_actual_global_queue", binary=binary)
                lock.execute("ROLLBACK")
            # The same explicitly selected rollback fixture is readable once
            # the SQLite lock is released; there is no fallback to empty state.
            (base / "ledger.json").write_text(json.dumps([{"fixture": "busy", "expected": dense}]))
            native_fixture_test(base, "matches_actual_global_queue", binary=binary)
            self.assertEqual(locked_db.read_bytes(), unchanged)
            self.assertEqual(list((base / "missing").iterdir()), [])
            self.assertEqual([(path, path.read_bytes()) for path, _ in snapshots], snapshots)


    def test_recorded_status_and_scoped_queue_against_actual_stdio(self):
        with workflow_fixture() as data:
            base, env, database, checkout, workspace, other, head, terminal, former = data
            before = snapshot(database, base / "before")
            original = before.read_bytes()
            binary = native_test_binary()
            ordered = {}
            token = None
            wanted = {BLOCKED: "queued", PENDING: "awaiting_candidate", VERIFIED: "verified",
                      TERMINAL: "cancelled", FAILED: "failed"}
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile), server("core", env, [*CORE, *flags], stderr=subprocess.DEVNULL) as (s, _):
                    values = {run_id: self.checked(s, "dev_results", {"run_id": run_id}) for run_id in wanted}
                    self.assertEqual({key: value["status"] for key, value in values.items()}, wanted)
                    self.assertEqual(values[VERIFIED]["review_decision"], "approved")
                    self.assertIsNone(values[VERIFIED]["pull_request"])
                    self.assertNotIn("fixture-private-token", json.dumps(values[VERIFIED]))
                    self.assertEqual(values[FAILED]["check_excerpt"], "Check failed (exit code 2): Rust tests: 2 passed, 1 failed.")
                    self.assertIsNone(values[TERMINAL]["review_decision"])
                    if profile == "full":
                        token = self.checked(s, "dev_session_open", {})["session_token"]
                        self.assertEqual(self.checked(s, "dev_results", {"run_id": VERIFIED, "session_token": token}),
                                         values[VERIFIED])
                        ordered = values
                    else:
                        self.assertEqual(values, ordered)
                        self.refusal(s, "dev_session_open", {}, "does not authorize")
                        self.refusal(s, "dev_results", {"run_id": VERIFIED, "session_token": token},
                                     "invalid or expired logical session capability")

            cases = []
            args = {view: {"workspace_id": workspace, "view": view, "limit": size}
                    for view, size in (("unfinished", 2), ("candidates", 1))}

            def fields(view, cursor, **override):
                return args[view] | {"cursor": cursor} | override

            def page(session, name, view, cursor=None, *, emit=None, **override):
                request = fields(view, cursor, **override)
                result = self.checked(session, "dev_queue", request)
                cases.append({"snapshot": name, **request, "expected": result, "emit": emit})
                return result

            def reject(session, name, view, cursor, reason, **override):
                request = fields(view, cursor, **override)
                self.refusal(session, "dev_queue", request, reason)
                cases.append({"snapshot": name, **request, "reason": reason})

            with server("core", env, [*CORE, "--read-only"], stderr=subprocess.DEVNULL) as (session, _):
                first = page(session, "before", "unfinished")
                unfinished = first["next_cursor"]
                second = page(session, "before", "unfinished", unfinished)
                self.assertEqual([x["run_id"] for x in first["runs"] + second["runs"]],
                                 [FAILED, VERIFIED, PENDING, BLOCKED])
                self.assertTrue(first["runs"][0]["stale_base"])
                self.assertEqual(second["runs"][0]["revision"], 3)
                self.assertEqual(second["runs"][0]["saved_at"], 1797405585)
                self.assertTrue(second["runs"][0]["has_draft"])
                self.assertNotIn("private fixture checkpoint", json.dumps(second))
                self.assertIsNone(second["next_cursor"])

                c1 = page(session, "before", "candidates")
                candidate = c1["next_cursor"]
                c2 = page(session, "before", "candidates", candidate)
                c3 = page(session, "before", "candidates", c2["next_cursor"])
                self.assertIsNone(c3["next_cursor"])
                self.assertNotIn("view", c1)
                self.assertNotIn("view", cursor_from_wire(candidate))
                candidates = c1["candidates"] + c2["candidates"] + c3["candidates"]
                self.assertEqual([(r["base_sha"], r["tree_sha"]) for r in candidates],
                                 sorted((r["base_sha"], r["tree_sha"]) for r in candidates))
                by_id = {r["run_id"]: r for r in candidates}
                self.assertEqual(set(by_id), {VERIFIED, "3" * 32, "4" * 32})
                chosen = by_id[VERIFIED]
                self.assertEqual((chosen["duplicate_count"], chosen["publication_count"], chosen["published"]),
                                 (1, 1, True))
                self.assertTrue(chosen["conflict"])
                self.assertIsNone(chosen["review_decision"])
                self.assertIsNone(chosen["merged"])
                self.assertIsNone(chosen["deployed"])
                self.assertTrue(by_id["4" * 32]["conflict"])
                self.assertTrue(by_id["3" * 32]["stale_base"])
                self.assertTrue(by_id["3" * 32]["published"])
                self.assertEqual(page(session, "before", "candidates", workspace_id=" SYNTHETIC WORKFLOW "), c1)
                same_head = page(session, "before", "candidates", workspace_id=other)
                self.assertEqual(same_head["head_sha"], head)

                for view, token in (("unfinished", unfinished), ("candidates", candidate)):
                    reject(session, "before", view, token, BAD_SCOPE, workspace_id=other)
                    missing_id = "00000000-0000-4000-8000-000000000000"
                    reject(session, "before", view, token, UNKNOWN, workspace_id=missing_id)
                    for raw in ("", "not+urlsafe!", "A" * 513, token + "=", "eHw"):
                        reject(session, "before", view, raw, BAD_CURSOR)
                    decoded = cursor_from_wire(token)
                    for change in ({"offset": True}, {"offset": -1}, {"offset": 1 << 63},
                                   {"head_sha": "0" * 40}, {"extra": True}, {"sequence": 1.0}):
                        reject(session, "before", view, cursor_to_wire(decoded | change), BAD_SCOPE)
                    for key in ("sequence", "offset", "workspace_id", "head_sha"):
                        reject(session, "before", view, cursor_to_wire({k: v for k, v in decoded.items() if k != key}), BAD_SCOPE)
                    reject(session, "before", view, cursor_to_wire(decoded | {"sequence": 10**80}), STALE)

                reject(session, "before", "unfinished", candidate, BAD_SCOPE)
                reject(session, "before", "candidates", unfinished, BAD_SCOPE)

                add_foreign_history(database, other)
                foreign = snapshot(database, base / "foreign")
                foreign_original = foreign.read_bytes()
                self.assertEqual(page(session, "foreign", "unfinished", unfinished), second)
                self.assertEqual(page(session, "foreign", "candidates", candidate), c2)

                # Unfinished includes hidden activity; candidates only tracks
                # currently or previously verified runs in this workspace.
                with patch.dict(os.environ, env):
                    run_store.save(terminal)
                after = snapshot(database, base / "after")
                after_data = after.read_bytes()
                reject(session, "after", "unfinished", unfinished, STALE)
                self.assertEqual(page(session, "after", "candidates", candidate), c2)
                refresh = page(session, "after", "unfinished")
                self.assertEqual(refresh["runs"], first["runs"])
                self.assertGreater(cursor_from_wire(refresh["next_cursor"])["sequence"],
                                   cursor_from_wire(unfinished)["sequence"])

                # Check that a symlinked registered root is refused by the
                # native boundary even though its target stays in this fixture.
                if WITH_FIXTURE_GIT:
                    linked_git = base / "linked-git"
                    linked_git.symlink_to(checkout, target_is_directory=True)
                    wrong = base / "misbound"
                    wrong.mkdir(mode=0o700)
                    wrong_db = wrong / SNAPSHOT
                    shutil.copyfile(before, wrong_db)
                    wrong_db.chmod(0o600)
                    with closing(sqlite3.connect(wrong_db)) as db, db:
                        db.execute("UPDATE workspaces SET root_path=? WHERE id=?", (str(linked_git), workspace))
                    cases.append({"snapshot": "misbound", **fields("unfinished", None), "reason": UNKNOWN})

                # These candidate and unfinished cursors must be issued by the
                # native adapter and then consumed by the actual Python MCP.
                page(session, "after", "unfinished", emit="unfinished")
                page(session, "after", "candidates", emit="candidates")
                emitted = native_queue(base, binary, cases, plan_workspace=workspace)
                if emitted is not None:
                    self.assertEqual(set(emitted), {"candidates", "unfinished"})
                    self.assertEqual(
                        self.checked(session, "dev_queue", fields("unfinished", emitted["unfinished"])), second
                        | {"next_cursor": None}
                    )
                    self.assertEqual(self.checked(session, "dev_queue", fields("candidates", emitted["candidates"])), c2)

                cases = []
                with patch.dict(os.environ, env):
                    run_store.save(former)
                updated = snapshot(database, base / "updated")
                updated_data = updated.read_bytes()
                reject(session, "updated", "candidates", candidate, STALE)
                refreshed_candidate = page(session, "updated", "candidates")
                self.assertEqual(refreshed_candidate["candidates"], c1["candidates"])
                self.assertGreater(cursor_from_wire(refreshed_candidate["next_cursor"])["sequence"],
                                   cursor_from_wire(candidate)["sequence"])

                # Issue cursors on the current HEAD before moving the actual Git ref.
                refreshed_unfinished = page(session, "updated", "unfinished")
                native_queue(base, binary, cases)
                cases = []
                git(base, checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgSign=false", "commit", "--quiet", "--allow-empty", "-m", "move synthetic HEAD")
                for view, previous in (("unfinished", refreshed_unfinished), ("candidates", refreshed_candidate)):
                    reject(session, "updated", view, previous["next_cursor"], BAD_SCOPE)
                    moved = page(session, "updated", view)
                    self.assertNotEqual(moved["head_sha"], head)
                    self.assertTrue(all(item["stale_base"] for item in moved["runs" if view == "unfinished" else "candidates"]))
                native_queue(base, binary, cases)

            (base / "linked").symlink_to(base / "before", target_is_directory=True)
            version = snapshot(database, base / "old-schema")
            with closing(sqlite3.connect(version)) as db:
                db.execute("PRAGMA user_version=9")
            sidecar = snapshot(database, base / "with-sidecar")
            Path(f"{sidecar}-wal").touch(mode=0o600)
            mismatch = snapshot(database, base / "bad-run")
            with closing(sqlite3.connect(mismatch)) as db:
                db.execute("UPDATE workflow_runs SET status='failed' WHERE id = ?", (VERIFIED,))
                db.commit()

            contract = {"runs": [{key: value[key] for key in MODEL_FIELDS} for value in ordered.values()],
                        "blocked": BLOCKED, "bad_run": VERIFIED}
            (base / "contract.json").write_text(json.dumps(contract))
            native_fixture_test(base, "matches_actual_python_workflow_fixtures", binary=binary)
            self.assertEqual(before.read_bytes(), original)
            self.assertEqual(foreign.read_bytes(), foreign_original)
            self.assertEqual(after.read_bytes(), after_data)
            self.assertEqual(updated.read_bytes(), updated_data)


if __name__ == "__main__":
    if "--with-fixture-git" in sys.argv:
        WITH_FIXTURE_GIT = True
        sys.argv.remove("--with-fixture-git")
    unittest.main()
