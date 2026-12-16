"""Real Python stdio vs test-only Rust v10 run projections; no live services."""

import base64
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from catalog_parity import PROFILES
from check import CORE, HERE, SNAPSHOT, git, server
from check_project_catalog import call, repo_at
from mcp_lab import run_store
from mcp_lab.state import list_workspaces, register_workspace

BLOCKED, PENDING, VERIFIED, TERMINAL, FAILED, OTHER, LEGACY = [c * 32 for c in "abcd126"]
MODEL_FIELDS = ("run_id", "status", "task_id", "review_decision", "review_verified_tree")
BAD_SCOPE = "queue cursor does not match this workspace and HEAD"
STALE = "queue changed since the cursor was issued; restart paging"


def cursor_from_wire(token):
    return json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))) if token else None


def scope(workspace, head):
    return {"workspace_id": workspace, "head_sha": head, "view": "unfinished"}


def state_env(home, database_dir):
    return {"HOME": str(home), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(database_dir),
            "PYTHONDONTWRITEBYTECODE": "1"}


def snapshot(database, destination):
    for suffix in ("-wal", "-shm", "-journal"):
        if Path(f"{database}{suffix}").exists():
            raise AssertionError("snapshot source is not closed")
    destination.mkdir(mode=0o700)
    path = destination / SNAPSHOT
    shutil.copyfile(database, path)
    path.chmod(0o600)
    return path


def native_fixture_test(root):
    # Find this exact Cargo test artifact, not a pre-existing runtime binary.
    build = subprocess.run(
        ["cargo", "test", "--release", "--locked", "--offline", "--no-run", "--message-format=json"],
        cwd=HERE, capture_output=True, text=True, timeout=100,
    )
    if build.returncode:
        raise AssertionError(build.stderr or build.stdout)
    artifacts = [json.loads(line) for line in build.stdout.splitlines()]
    targets = [
        item["executable"] for item in artifacts if item.get("reason") == "compiler-artifact"
        and item.get("executable") and item["target"]["name"] == "mcp-lab-core-spike"
        and item["profile"]["test"]
    ]
    if len(targets) != 1:
        raise AssertionError("expected one test-only Rust binary")
    decoy = root / "must-not-open"
    env = {"HOME": str(root), "PATH": os.defpath, "MCP_LAB_WORKFLOW_FIXTURE": str(root),
           "MCP_LAB_STATE_DIR": str(decoy)}
    result = subprocess.run(
        [targets[0], "--ignored", "--exact", "workflow_contract::matches_actual_python_workflow_fixtures"],
        env=env, capture_output=True, text=True, timeout=15,
    )
    if result.returncode or "1 passed" not in result.stdout:
        raise AssertionError(result.stdout + result.stderr)
    if decoy.exists():
        raise AssertionError("native reader opened a registry outside its snapshots")


@contextmanager
def workflow_fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-workflow-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source = base / "python-state"
        checkout, other = base / "primary", base / "secondary"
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
                       "checkpoint": {"revision": 3, "saved_at": "2026-01-02T03:04:05Z",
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
            for run in (blocked, pending, verified, terminal, failed, unrelated):
                run_store.save(run)
            if (run_store.ready_status(BLOCKED), run_store.ready_status(OTHER)) != (None, "queued"):
                raise AssertionError("fixture blocked run is unexpectedly ready")
            receipt = next(item for item in run_store.recent_runs(10) if item["id"] == VERIFIED)
            if receipt["delivery_status"] != "pending":
                raise AssertionError("fixture falsely appears published")
        database = source / "state.sqlite3"
        yield base, env, database, checkout, first.id, second.id, head, other_head, terminal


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

    def test_recorded_status_and_scoped_queue_against_actual_stdio(self):
        with workflow_fixture() as data:
            base, env, database, checkout, workspace, other, head, other_head, terminal = data
            before = snapshot(database, base / "before")
            original = before.read_bytes()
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

            pages, refusals = [], []
            with server("core", env, [*CORE, "--read-only"], stderr=subprocess.DEVNULL) as (s, _):
                args = {"workspace_id": workspace, "view": "unfinished", "limit": 2}
                first = self.checked(s, "dev_queue", args)
                raw = first["next_cursor"]
                second = self.checked(s, "dev_queue", args | {"cursor": raw})
                self.assertEqual([x["run_id"] for x in first["runs"] + second["runs"]],
                                 [FAILED, VERIFIED, PENDING, BLOCKED])
                self.assertTrue(first["runs"][0]["stale_base"])
                self.assertEqual(second["runs"][0]["revision"], 3)
                self.assertTrue(second["runs"][0]["has_draft"])
                self.assertNotIn("private fixture checkpoint", json.dumps(second))
                self.assertIsNone(second["next_cursor"])
                candidate = self.checked(s, "dev_queue", {"workspace_id": workspace, "limit": 2})["candidates"]
                self.assertEqual([x["run_id"] for x in candidate], [VERIFIED])
                self.assertFalse(candidate[0]["published"])
                self.assertIsNone(candidate[0]["merged"])
                self.assertIsNone(candidate[0]["deployed"])

                cursor = cursor_from_wire(raw)

                def add_page(name, current_scope, input_cursor, result):
                    pages.append({"snapshot": name, "scope": current_scope, "limit": 2,
                                  "cursor": input_cursor,
                                  "expected": result | {"next_cursor": cursor_from_wire(result["next_cursor"])}})

                def reject(name, current_scope, reason, supplied=cursor):
                    refusals.append({"snapshot": name, "scope": current_scope, "cursor": supplied, "reason": reason})

                initial = scope(workspace, head)
                add_page("before", initial, None, first)
                add_page("before", initial, cursor, second)
                self.refusal(s, "dev_queue", args | {"workspace_id": other, "cursor": raw}, BAD_SCOPE)
                reject("before", scope(other, other_head), BAD_SCOPE)
                self.refusal(s, "dev_queue", args | {"view": "candidates", "cursor": raw}, BAD_SCOPE)
                reject("before", initial | {"view": "candidates"}, "expected a bounded unfinished view for a synthetic workspace and HEAD")
                self.refusal(s, "dev_queue", args | {"cursor": "not+urlsafe!"}, "invalid queue cursor")

                # A hidden, cancelled run still advances this workspace's watermark.
                with patch.dict(os.environ, env):
                    run_store.save(terminal)
                after = snapshot(database, base / "after")
                after_data = after.read_bytes()
                self.refusal(s, "dev_queue", args | {"cursor": raw}, STALE)
                reject("after", initial, STALE)
                refresh = self.checked(s, "dev_queue", args)
                self.assertEqual(refresh["runs"], first["runs"])
                self.assertGreater(cursor_from_wire(refresh["next_cursor"])["sequence"], cursor["sequence"])
                add_page("after", initial, None, refresh)

                git(base, checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgSign=false", "commit", "--quiet", "--allow-empty", "-m", "move synthetic HEAD")
                self.refusal(s, "dev_queue", args | {"cursor": refresh["next_cursor"]}, BAD_SCOPE)
                changed = self.checked(s, "dev_queue", args)
                moved = scope(workspace, changed["head_sha"])
                self.assertNotEqual(moved["head_sha"], head)
                self.assertTrue(all(row["stale_base"] for row in changed["runs"]))
                reject("after", moved, BAD_SCOPE, cursor_from_wire(refresh["next_cursor"]))
                add_page("after", moved, None, changed)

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
                        "blocked": BLOCKED, "pages": pages, "refusals": refusals, "bad_run": VERIFIED}
            (base / "contract.json").write_text(json.dumps(contract))
            native_fixture_test(base)
            self.assertEqual(before.read_bytes(), original)
            self.assertEqual(after.read_bytes(), after_data)


if __name__ == "__main__":
    unittest.main()
