"""Differential dev_results and real process-bound sessions on private fixtures."""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from catalog_parity import PROFILES, stdio
from check import CORE, RUST, SNAPSHOT, call_params, server
from check_project_catalog import WRITABLE, call
from check_workspace_lifecycle import wait_for_registry_open
from check_workspace_rename import observe_fixture_open
from mcp_lab import run_store
from mcp_lab.state import register_workspace

RESULTS = "dev_results"
SESSION = "dev_session_open"
IDS = {name: f"{index:032x}" for index, name in enumerate((
    "verified", "pending", "terminal", "unittest", "rust_tests", "compiler", "pytest", "npm", "npm_unknown",
    "timeout", "killed", "rebase_ok", "rebase_failed", "foreign", "other_run", "linked", "token_in_log",
    "legacy", "bad_legacy", "rollback", "resource_impossible",
), 1)}
ATTEMPT_TOKEN = "private-fixture-attempt-capability"
RAW = "fixture-secret-not-an-evidence-field"
DENIED = "this connection does not authorize the requested operation"
EXPIRED = "invalid or expired logical session capability"


def error(text):
    return {"isError": True, "content": [{"text": text, "type": "text"}]}


def exposed_error(tool, message):
    return error(f"Error executing tool {tool}: {message}")


def args(key, token=None):
    return {"run_id": IDS[key], **({"session_token": token} if token is not None else {})}


def receipt(root, key, *, wrong_id=None):
    run_id = IDS[key]
    directory = root / "runs" / run_id
    directory.mkdir(mode=0o700)
    path = directory / "run.json"
    path.write_text(json.dumps({"id": wrong_id or run_id, "status": "cancelled", "attempts": []}))
    path.chmod(0o600)
    return path


def database_row(database, key):
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
        return (db.execute("SELECT id,status FROM workflow_runs WHERE id=?", (IDS[key],)).fetchall(),
                db.execute("SELECT run_id,status FROM workflow_events WHERE run_id=?", (IDS[key],)).fetchall())


def synthetic_records(fixture, foreign, workspace):
    runs = fixture / "runs"
    runs.mkdir(mode=0o700, exist_ok=True)

    def save(key, status, *, attempts=None, log=None, code=None, latest=None, **extra):
        run_id = IDS[key]
        directory = runs / run_id
        directory.mkdir(mode=0o700)
        history = [] if attempts is None else list(attempts)
        if log is not None:
            checked = directory / f"attempt-{len(history) + 1}"
            checked.mkdir(mode=0o700)
            (checked / "check.stderr.txt").write_bytes(log)
            (checked / "input.patch").write_bytes(b"synthetic input must not be opened")
            history.append({"id": "a" * 32, "status": status, "check_exit_code": code,
                            "verified_tree": "b" * 40 if status == "verified" else None,
                            "directory": str(checked), "error": "fixture result"})
        if latest is not None:
            requested = directory / "attempt-1" if key == "linked" else latest
            if key == "linked":
                requested.symlink_to(latest, target_is_directory=True)
            history.append({"id": "a" * 32, "status": status, "check_exit_code": code, "directory": str(requested)})
        run_store.save({"id": run_id, "workspace_id": workspace.id, "status": status, "attempts": history,
                        "beads_task": "fixture-task", "request": RAW, "beads_attempt": ATTEMPT_TOKEN,
                        "beads_principal": "fixture-process-owner", "beads_label": "Known synthetic agent", **extra})

    save("verified", "verified", attempts=[
        {"id": f"fixture-history-{n}", "status": "failed", "error": "é" * 555, "base_commit": "c" * 40}
        for n in range(5)
    ], log=("é\r\nline\rmore-" * 101).encode(), code=0,
         review={"decision": "approved", "verified_tree": "b" * 40},
         delivery={"pull_request": {"url": "https://github.com/example/synthetic/pull/42", "draft": True}},
         beads_outcome={"task_id": "fixture-task", "status": "closed"})
    save("pending", "awaiting_candidate")
    save("terminal", "cancelled")
    for key, code, tail in (
        ("unittest", 1, "FAIL: test_a (suite.Cases.test_a)\nFAIL: again (suite.Cases.test_a)\n"
                        "ERROR: test_b (suite.Cases.test_b)\nFAILED (failures=2, errors=1)\n"),
        ("rust_tests", 101, "test result: FAILED. 2 passed; 1 failed; 0 ignored\n"),
        ("compiler", 101, "error[E0425]: synthetic\nerror[E0308]: synthetic\nerror[E0425]: duplicate\n"),
        ("pytest", 1, "===== 3 failed, 2 passed in 1.23s =====\n"),
        ("npm", 1, "npm error code ENOSPC\n"),
        ("npm_unknown", 1, "npm error code EUNRELATED\n"),
        ("timeout", 124, RAW),
        ("killed", 137, RAW),
    ):
        save(key, "failed", code=code, log=(RAW * 800 + "\n" + tail).encode())
    save("rebase_ok", "queued", code=0, log=RAW.encode(), rebase_check={"generation": 2})
    save("rebase_failed", "failed", code=1, log=RAW.encode(),
         rebase_check={"generation": 2}, error="candidate HEAD changed")
    save("resource_impossible", "failed", code=1, log=RAW.encode(),
         rebase_check={"generation": 3}, error="resource request is impossible: " + RAW)

    save("foreign", "verified", latest=foreign, code=0)
    save("other_run", "verified", latest=runs / IDS["verified"] / "attempt-6", code=0)
    save("linked", "verified", latest=foreign, code=0)
    save("token_in_log", "verified", log=ATTEMPT_TOKEN.encode(), code=0)
    receipt(fixture, "legacy")
    receipt(fixture, "bad_legacy", wrong_id=IDS["terminal"])
    receipt(fixture, "rollback")


@contextmanager
def fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-dev-results-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source, foreign, workspace_path = base / "fixture", base / "foreign-logs", base / "workspace"
        for directory in (source, foreign, workspace_path):
            directory.mkdir(mode=0o700)
        (foreign / "check.stderr.txt").write_text(RAW)
        env = {"HOME": str(base), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}
        py = env | {"MCP_LAB_STATE_DIR": str(source)}
        decoy = base / "must-not-open"
        rust = env | {"MCP_LAB_STATE_DIR": str(decoy), "MCP_LAB_SPIKE_DIR": str(source)}
        with patch.dict(os.environ, py):
            workspace = register_workspace("Synthetic results", workspace_path)
            synthetic_records(source, foreign, workspace)
        database = source / "state.sqlite3"
        writable, immutable = source / WRITABLE, source / SNAPSHOT
        for path in (writable, immutable):
            shutil.copyfile(database, path)
            path.chmod(0o600)
        yield source, foreign, decoy, py, rust, database, writable, immutable


class DevResults(unittest.TestCase):
    def success(self, session, name, request=None):
        value = call(session, name, request)
        self.assertFalse(value["isError"], (name, value["content"][0]))
        return value

    def test_wire_results_three_profiles_and_exact_log_summaries(self):
        with fixture() as data:
            source, _, decoy, py, rust, database, writable, immutable = data
            original = [p.read_bytes() for p in (database, writable, immutable)]
            excerpts = {
                "pending": "", "terminal": "",
                "unittest": "Check failed (exit code 1): 2 failures, 1 errors. Tests: suite.Cases.test_a, suite.Cases.test_b.",
                "rust_tests": "Check failed (exit code 101): Rust tests: 2 passed, 1 failed.",
                "compiler": "Check failed (exit code 101): Rust compiler codes: E0425, E0308.",
                "pytest": "Check failed (exit code 1): pytest: 3 failed.",
                "npm": "Check failed (exit code 1): npm code ENOSPC.",
                "npm_unknown": "Check failed (exit code 1).",
                "timeout": "Check failed (exit code 124): execution timeout.",
                "killed": "Check failed (exit code 137): process killed (resource limit or signal).",
                "rebase_ok": "", "rebase_failed": "candidate HEAD changed",
                "resource_impossible": (
                    "Verification did not start: the requested resources exceed Broker limits. "
                    "Check the approved test profile and Broker limits before retrying."
                ),
            }
            obsolete_log = source / "runs" / IDS["resource_impossible"] / "attempt-1/check.stderr.txt"
            checks = ["verified", *excerpts]
            for profile, flags in PROFILES.items():
                with (self.subTest(profile=profile), observe_fixture_open(obsolete_log) as opened,
                      server("core", py, [*CORE, *flags], stderr=subprocess.DEVNULL) as (s, _)):
                    expected = {key: self.success(s, RESULTS, args(key)) for key in checks}
                    self.assertFalse(opened(), "Python read logs from before the rejected candidate")
                    errors = [
                        call(s, RESULTS, {"run_id": "../unknown"}),
                        call(s, RESULTS, {"run_id": "f" * 32}),
                        call(s, RESULTS, args("pending", "not-a-token")),
                    ]
                with (self.subTest(rust_profile=profile), observe_fixture_open(obsolete_log) as opened,
                      server("rust", rust, [RUST, *flags]) as (s, _)):
                    self.assertIn("dev_queue", s.list_tools())
                    queue = call(s, "dev_queue", {})
                    self.assertTrue(queue["isError"])
                    self.assertIn("requires an explicitly enabled closed fixture", queue["content"][0]["text"])
                    actual = {key: self.success(s, RESULTS, args(key)) for key in checks}
                    self.assertFalse(opened(), "Rust read logs from before the rejected candidate")
                    self.assertEqual(actual, expected)
                    self.assertEqual([
                        call(s, RESULTS, {"run_id": "../unknown"}),
                        call(s, RESULTS, {"run_id": "f" * 32}),
                        call(s, RESULTS, args("pending", "not-a-token")),
                    ], errors)
                    if profile != "full":
                        self.assertEqual(call(s, SESSION), exposed_error(SESSION, DENIED))
                self.assertEqual(errors, [exposed_error(RESULTS, "use a valid workflow run ID"), exposed_error(RESULTS, "unknown local run"), exposed_error(RESULTS, EXPIRED)])
                for key, expected_excerpt in excerpts.items():
                    self.assertEqual(actual[key]["structuredContent"]["check_excerpt"], expected_excerpt)
                verified = actual["verified"]["structuredContent"]
                self.assertEqual(len(verified["check_excerpt"]), 512)
                self.assertIn("é\nline\nmore", verified["check_excerpt"])
                self.assertEqual(len(verified["attempts"]), 5)
                self.assertEqual(verified["attempts"][0]["id"], "fixture-history-1")
                self.assertEqual(verified["review_decision"], "approved")
                self.assertNotIn(ATTEMPT_TOKEN, json.dumps(actual))
                self.assertNotIn(RAW, json.dumps(actual))
            self.assertEqual([p.read_bytes() for p in (database, writable, immutable)], original)
            self.assertFalse(decoy.exists())
            self.assertTrue((source / "runs" / IDS["verified"] / "attempt-6" / "input.patch").is_file())

    def test_real_sessions_have_process_scope_and_distinct_ownership(self):
        with fixture() as data:
            source, _, _, py, rust, database, writable, _ = data
            opted = rust | {"MCP_LAB_SPIKE_WRITABLE": "1"}
            for kind, env, command, db in (("core", py, CORE, database), ("rust", opted, [RUST], writable)):
                with self.subTest(kind=kind), server(kind, env, command, stderr=subprocess.DEVNULL) as (s, _):
                    one = self.success(s, SESSION)["structuredContent"]
                    two = self.success(s, SESSION)["structuredContent"]
                    self.assertRegex(one["session_token"], r"^[0-9a-f]{32}\.[0-9a-f]{64}$")
                    self.assertEqual(one["session_id"], "mcplab-session-" + one["session_token"].split(".")[0])
                    self.assertNotEqual(one["session_token"], two["session_token"])
                    with closing(sqlite3.connect(db)) as sql:
                        sql.execute("UPDATE workflow_runs SET payload=json_set(payload,'$.beads_principal',?) WHERE id=?",
                                    (one["session_id"], IDS["verified"]))
                        sql.commit()
                    for token, current in ((one["session_token"], True), (two["session_token"], False), (None, False)):
                        reply = self.success(s, RESULTS, args("verified", token))
                        self.assertEqual(reply["structuredContent"]["ownership"]["current"], current)
                        self.assertEqual(reply["structuredContent"]["ownership"]["agent_id"], one["session_id"])
                        self.assertFalse(one["session_token"] in json.dumps(reply), "results echoed a session token")
                    tampered = one["session_token"][:-1] + ("0" if one["session_token"][-1] != "0" else "1")
                    self.assertEqual(call(s, RESULTS, args("verified", tampered)), exposed_error(RESULTS, EXPIRED))
                    self.assertTrue(self.success(s, RESULTS, args("verified", one["session_token"]))["structuredContent"]["ownership"]["current"])
                with server(kind, env, command, stderr=subprocess.DEVNULL) as (s, _):
                    self.assertEqual(call(s, RESULTS, args("verified", one["session_token"])), exposed_error(RESULTS, EXPIRED))
                    self.assertFalse(self.success(s, RESULTS, args("verified"))["structuredContent"]["ownership"]["current"])
            missing = source.parent / "unavailable-fixture"
            with server("rust", rust | {"MCP_LAB_SPIKE_DIR": str(missing)}) as (s, _):
                self.success(s, SESSION)  # Issue process-local authority without a registry.
                self.assertFalse(missing.exists())
            with observe_fixture_open(source) as opened:
                with server("rust", opted, [RUST, "--project-management"]) as (s, _):
                    self.assertEqual(call(s, SESSION), exposed_error(SESSION, DENIED))
                    self.assertEqual(call(s, RESULTS, args("verified", "invalid")), exposed_error(RESULTS, EXPIRED))
                    self.assertEqual(call(s, RESULTS, {"run_id": "../bad"}), exposed_error(RESULTS, "use a valid workflow run ID"))
                    reply = s.rpc("tools/call", call_params(RESULTS, args("verified") | {"workspace_id": "wrong"}))
                    self.assertEqual(reply["error"]["code"], -32602)
                    self.assertFalse(opened(), "denials must precede fixture access")
                    self.success(s, RESULTS, args("verified"))
                    self.assertTrue(opened())

    def test_legacy_restricted_read_and_full_single_import_with_restart(self):
        with fixture() as data:
            source, _, decoy, py, rust, database, writable, immutable = data
            opted = rust | {"MCP_LAB_SPIKE_WRITABLE": "1"}
            initial = [p.read_bytes() for p in (database, writable, immutable)]
            for profile in ("read_only", "project_management"):
                flags = PROFILES[profile]
                with server("core", py, [*CORE, *flags], stderr=subprocess.DEVNULL) as (s, _):
                    expected = self.success(s, RESULTS, args("legacy"))
                    bad = call(s, RESULTS, args("bad_legacy"))
                with server("rust", opted, [RUST, *flags]) as (s, _):
                    self.assertEqual(self.success(s, RESULTS, args("legacy")), expected)
                    self.assertEqual(call(s, RESULTS, args("bad_legacy")), bad)
                self.assertEqual(bad, exposed_error(RESULTS, "legacy workflow ID does not match its directory"))
                self.assertEqual([p.read_bytes() for p in (database, writable, immutable)], initial)
            with server("rust", rust, [RUST]) as (s, _):
                self.assertEqual(call(s, RESULTS, args("legacy")), exposed_error(RESULTS, "legacy workflow import requires a writable fixture"))
            self.assertEqual(database_row(immutable, "legacy"), ([], []))
            self.assertEqual(database_row(writable, "legacy"), ([], []))
            with server("core", py, CORE, stderr=subprocess.DEVNULL) as (s, _):
                expected = self.success(s, RESULTS, args("legacy"))

            # Two stdio servers contend for the same owner-private writer.
            with stdio([RUST], opted, 12) as (one, _), stdio([RUST], opted, 12) as (two, _):
                for session in (one, two):
                    session.initialize("legacy-import")
                    session.send("notifications/initialized", {})
                with closing(sqlite3.connect(writable)) as blocker:
                    blocker.execute("BEGIN IMMEDIATE")
                    for session in (one, two):
                        session.seq += 1
                        session.send("tools/call", call_params(RESULTS, args("legacy")), id=session.seq)
                    try:
                        self.assertFalse(wait_for_registry_open([one.process, two.process], writable))
                    finally:
                        blocker.rollback()
                for session in (one, two):
                    message = session.read()
                    while message is not None and "method" in message:
                        session.notice(message)
                        message = session.read()
                    self.assertIsNotNone(message)
                    self.assertEqual(message["id"], session.seq)
                    self.assertEqual(message["result"], expected)
            stored = ([(IDS["legacy"], "cancelled")], [(IDS["legacy"], "cancelled")])
            self.assertEqual(database_row(database, "legacy"), stored)
            self.assertEqual(database_row(writable, "legacy"), stored)
            (source / "runs" / IDS["legacy"] / "run.json").rename(source / "legacy-input-retained.json")
            for flags in (PROFILES["full"], PROFILES["read_only"]):
                with server("rust", opted, [RUST, *flags]) as (s, _):
                    self.assertEqual(self.success(s, RESULTS, args("legacy")), expected)
                self.assertEqual(database_row(writable, "legacy"), stored)
            self.assertEqual(immutable.read_bytes(), initial[2])
            self.assertFalse(decoy.exists())

            with closing(sqlite3.connect(writable)) as sql:
                sql.execute("""CREATE TRIGGER reject_fixture_event BEFORE INSERT ON workflow_events
                               BEGIN SELECT RAISE(ABORT, 'fixture event refusal'); END""")
                sql.commit()
            with server("rust", opted, [RUST]) as (s, _):
                self.assertEqual(call(s, RESULTS, args("rollback")), error("Error executing tool dev_results"))
            self.assertEqual(database_row(writable, "rollback"), ([], []))

    def test_logs_are_bound_to_this_run_and_never_its_input_or_outside_material(self):
        with fixture() as data:
            source, foreign, _, _, rust, _, _, _ = data
            known = source / "runs" / IDS["verified"] / "attempt-6"
            killed = source / "runs" / IDS["killed"] / "attempt-1"
            with observe_fixture_open(foreign) as outside, observe_fixture_open(known) as other_run:
                with server("rust", rust, [RUST]) as (s, _):
                    for key in ("foreign", "other_run", "linked"):
                        value = self.success(s, RESULTS, args(key))["structuredContent"]
                        self.assertEqual(value["check_excerpt"], "")
                    pending_dir = source / "runs" / IDS["pending"]
                    pending_dir.rmdir()
                    pending_dir.symlink_to(foreign, target_is_directory=True)
                    self.assertEqual(call(s, RESULTS, args("pending")),
                                     exposed_error(RESULTS, "invalid local run directory"))
                    self.assertFalse(outside() or other_run())
                    with observe_fixture_open(known / "input.patch") as input_opened:
                        self.success(s, RESULTS, args("verified"))
                        self.assertFalse(input_opened())
                    with observe_fixture_open(killed) as killed_opened:
                        self.assertIn("process killed", self.success(s, RESULTS, args("killed"))["structuredContent"]["check_excerpt"])
                        self.assertFalse(killed_opened())
                    leaked = call(s, RESULTS, args("token_in_log"))
                    self.assertEqual(leaked, exposed_error(RESULTS, "workflow evidence contains private material"))
                    self.assertFalse(ATTEMPT_TOKEN in json.dumps(leaked), "results echoed the attempt token")
                    known_log = known / "check.stderr.txt"
                    foreign_log = foreign / "check.stderr.txt"
                    known_log.rename(known / "retained-by-test.txt")
                    known_log.symlink_to(foreign_log)
                    with observe_fixture_open(foreign_log) as linked_file:
                        summary = self.success(s, RESULTS, args("verified"))["structuredContent"]["check_excerpt"]
                        self.assertEqual(summary, "")
                        self.assertFalse(linked_file())
                    known_log.unlink()
                    issued = self.success(s, SESSION)["structuredContent"]["session_token"]
                    known_log.write_text(f"fixture log included {issued}")
                    leaked_session = call(s, RESULTS, args("verified"))
                    self.assertFalse(issued in json.dumps(leaked_session), "results echoed a session token")
                    self.assertEqual(leaked_session, exposed_error(RESULTS, "workflow evidence contains private material"))


if __name__ == "__main__":
    unittest.main()
