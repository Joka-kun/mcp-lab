"""Private stdio tests with the manifest-pinned Beads binary, never a CLI double."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from catalog_parity import stdio
from check import RUST, SCHEMA_VERSION, call_params
from mcp_lab import backup, beads
from mcp_lab.state import register_workspace


DIGEST = "9185e9798ba044b288e781f7d57f28a48f558654e94572473e49991826e69930"
DB = "workspace-fixture-write.sqlite3"
CREATE = dict(title="--help", description="Пример 🧪", idempotency_key="native-retry-one")
CAS = dict(expected_status="open", expected_assignee="")
EMPTY = hashlib.sha256(b"").hexdigest()


def success(reply):
    if reply.get("isError"):
        raise AssertionError(reply)
    return reply["structuredContent"]


@contextmanager
def connection(env, *flags):
    with stdio([RUST, "server", "run", *flags], env, 240) as (session, _):
        session.initialize("owner")
        session.send("notifications/initialized", {})
        yield lambda name, **args: session.request("tools/call", call_params(name, args))


@contextmanager
def locked(path, mode=fcntl.LOCK_EX):
    with path.open("rb") as stream:
        fcntl.flock(stream, mode | fcntl.LOCK_NB)
        yield


@contextmanager
def owner(bd=None):
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        base = Path(tmp)
        root = base / "owner"
        root.mkdir(mode=0o700)
        state = root / "state"
        state.mkdir(mode=0o700)
        workspace = root / "workspaces" / "alpha"
        workspace.mkdir(parents=True)
        other = workspace.with_name("beta")
        other.mkdir()
        (root / "state.maintenance.lock").touch(mode=0o600)
        registry = base / "source"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(registry)}):
            wid = register_workspace("alpha", workspace).id
            register_workspace("beta", other)
        shutil.copy(registry / "state.sqlite3", state / DB)
        if bd is not None:
            (root / "native").mkdir(mode=0o700)
            binary = root / "native" / "bd"
            shutil.copyfile(bd, binary)
            binary.chmod(0o500)
        env = dict(HOME=str(base), PATH=os.defpath, MCP_LAB_SPIKE_DIR=str(root),
                   MCP_LAB_SPIKE_WRITABLE="1", MCP_LAB_SPIKE_BEADS="owner")
        yield root, state, wid, env


class Guards(unittest.TestCase):
    def test_denials_precede_provisioning(self):
        with owner() as (root, state, wid, env):
            for flag in ("--read-only", "--project-management"):
                with connection(env, flag) as call:
                    self.assertTrue(call("dev_task_create", workspace_id=wid, **CREATE)["isError"])
                    self.assertTrue(call("dev_task_update", workspace_id=wid)["isError"])
            with connection(env) as call:
                self.assertEqual(len(success(call("workspace_list"))["result"]), 2)
                self.assertTrue(call("dev_tasks", workspace_id=wid)["isError"])
                for overrides in ({"actor": "untrusted"}, {"session_token": "untrusted"},
                                  {"title": ""}, {"priority": True}, {"issue_type": "alien"},
                                  {"idempotency_key": "short"}, {"workspace_id": "../other"},
                                  {"workspace_id": "alpha"}):
                    reply = call("dev_task_create", **({"workspace_id": wid, **CREATE} | overrides))
                    self.assertTrue(reply["isError"], overrides)
                with locked(root / "state.maintenance.lock"):
                    self.assertTrue(call("workspace_list")["isError"])
                    self.assertTrue(call("dev_task_create", workspace_id=wid, **CREATE)["isError"])
                marker = root / "state.restore-pending"
                marker.touch()
                self.assertTrue(call("workspace_list")["isError"])
                marker.unlink()
                (root / "workspaces/alpha/.beads").mkdir()
                self.assertTrue(call("dev_task_create", workspace_id=wid, **CREATE)["isError"])
            self.assertEqual(list(state.iterdir()), [state / DB])

    def test_untrusted_binary_and_links(self):
        with owner() as (root, state, wid, env), connection(env) as call:
            (root / "native").mkdir(mode=0o700)
            (root / "native/bd").write_bytes(b"not the pinned binary")
            outside = Path(env["HOME"]) / "outside"
            outside.mkdir(mode=0o700)
            (state / "beads").symlink_to(outside)
            self.assertTrue(call("dev_task_create", workspace_id=wid, **CREATE)["isError"])
            self.assertFalse(list(outside.iterdir()))
            (state / "beads").unlink()
            self.assertTrue(call("dev_task_create", workspace_id=wid, **CREATE)["isError"])
            self.assertFalse(list((state / "beads").iterdir()))
            self.assertFalse((state / f"beads-{wid}.ready").exists())


    def test_backup_guards_and_registry_only_restore(self):
        with owner() as (root, state, wid, env), connection(env) as call:
            def action(op, **args):
                return call("lab_backup", action=op, **args)

            self.assertEqual(success(action("list")), {"backups": []})
            with locked(root / "state.maintenance.lock", fcntl.LOCK_SH):
                self.assertTrue(action("create")["isError"])
            for profile in ("--read-only", "--project-management"):
                with connection(env, profile) as restricted:
                    self.assertTrue(restricted("lab_backup", action="create")["isError"])
                    self.assertTrue(restricted("lab_backup", action="restore", confirmed=True,
                                               reference="anything")["isError"])
            self.assertFalse((root / "backups").exists())
            saved = success(action("create"))
            before = state.stat().st_ino
            bundle = Path(saved["path"])
            self.assertEqual(backup.verify_backup(bundle), success(action("verify")))
            with closing(sqlite3.connect(state / DB)) as db:
                db.execute("UPDATE workspaces SET name='changed' WHERE id=?", (wid,))
                db.commit()
            for ref in (saved["id"], saved["path"]):
                self.assertTrue(action("restore", reference=ref)["isError"])
                self.assertTrue(action("restore", reference=ref, confirmed="yes")["isError"])
            self.assertEqual(before, state.stat().st_ino)
            self.assertTrue(action("restore", reference="../" + saved["id"], confirmed=True)["isError"])
            self.assertTrue(action("verify", reference=str(root.parent / saved["id"]))["isError"])
            done = success(action("restore", reference=saved["path"], confirmed=True))
            self.assertEqual(Path(done["previous_state"]).stat().st_ino, before)
            self.assertEqual(success(call("workspace_list"))["result"][0]["name"], "alpha")
            self.assertFalse((root / "state.restore-pending").exists())
            self.assertEqual(backup.verify_backup(bundle), success(action("verify")))
            now = state.stat().st_ino
            receipt = bundle / "manifest.json"
            data = json.loads(receipt.read_text())
            receipt.write_text(json.dumps(data | {"state_dir": str(root.parent)}))
            self.assertTrue(action("restore", reference=saved["id"], confirmed=True)["isError"])
            database = bundle / "state/state.sqlite3"
            with closing(sqlite3.connect(database)) as db:
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
                db.commit()
            data["files"]["state.sqlite3"] = hashlib.sha256(database.read_bytes()).hexdigest()
            receipt.write_text(json.dumps(data))
            self.assertTrue(action("restore", reference=saved["id"], confirmed=True)["isError"])
            self.assertEqual(state.stat().st_ino, now)
            (state / "migrated").mkdir(mode=0o700)
            self.assertTrue(action("create")["isError"])
            self.assertEqual(list((root / "backups").iterdir()), [bundle])

    def test_conflicting_modes(self):
        with owner() as (root, state, wid, env):
            for changes in ({"MCP_LAB_SPIKE_BEADS": "1"}, {"MCP_LAB_STATE_DIR": str(state)},
                            {"MCP_LAB_SPIKE_QUEUE": "1"}, {"MCP_LAB_SPIKE_WRITABLE": "0"}):
                result = subprocess.run([RUST, "server", "run"], env=env | changes, capture_output=True,
                                        input=b"", timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")


@unittest.skipUnless(os.environ.get("MCP_LAB_TEST_BD"), "supply the pinned Linux amd64 bd")
class NativeOwner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bd = Path(os.environ["MCP_LAB_TEST_BD"]).resolve()
        with cls.bd.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != DIGEST:
                raise AssertionError("untrusted native component")

    def test_create_update_dependency_and_close(self):
        with owner(self.bd) as (root, state, wid, env), connection(env) as raw:
            session = success(raw("dev_session_open"))

            def call(name, **args):
                return raw(name, workspace_id=wid, **args)
            new = success(call("dev_task_create", session_token=session["session_token"], **CREATE))
            self.assertTrue(new["created"])
            task = new["task"]
            first = task["id"]
            self.assertEqual(first, "alpha-" + hashlib.sha256(CREATE["idempotency_key"].encode()).hexdigest()[:16])
            self.assertEqual(task["title"], "--help")
            self.assertEqual((state / f"beads-{wid}.ready").read_bytes(), b"mcp-lab-beads-store-v1")
            store = state / "beads" / wid
            self.assertFalse((store / "issues.json").exists())
            self.assertFalse((root / "workspaces/alpha/.beads").exists())
            settings = beads._beads_environment(store, env["HOME"])
            def real(*args):
                return json.loads(subprocess.check_output([self.bd, "--sandbox", "--readonly", *args],
                                                         cwd=env["HOME"], env=settings, timeout=30))
            record, = real("show", first, "--json", "--brief-deps")
            self.assertEqual(record["created_by"], session["session_id"])
            self.assertEqual(beads._task_projection(record, detailed=True), task)
            self.assertFalse(success(call("dev_task_create", **CREATE))["created"])
            self.assertTrue(call("dev_task_create", **(CREATE | {"description": "changed"}))["isError"])
            edit = dict(task_id=first, **CAS, description="я" * 1001, append_notes="step 1",
                        expected_description_sha256=task["description_sha256"], expected_notes_sha256=EMPTY)
            changed = success(call("dev_task_update", **edit))
            self.assertTrue(changed["task"]["description_truncated"])
            self.assertEqual(changed["task"]["notes"], "step 1")
            self.assertTrue(call("dev_task_update", **edit)["isError"])
            self.assertTrue(call("dev_task_update", task_id=first, **CAS, status="in_progress")["isError"])
            page = success(call("dev_context", target=first, text_field="description", text_offset=998, text_limit=2))
            self.assertEqual(page["text"]["content"], "яя")
            self.assertEqual(page["text"]["next_offset"], 1000)
            second = success(call("dev_task_create", title="child", description="wait",
                                  idempotency_key="native-retry-two"))["task"]["id"]
            pair = dict(task_id=second, depends_on=first)
            self.assertTrue(success(call("dev_task_dependency", **pair))["changed"])
            self.assertFalse(success(call("dev_task_dependency", **pair))["changed"])
            self.assertTrue(call("dev_task_dependency", task_id=first, depends_on=second)["isError"])
            ready = lambda: [r["id"] for r in success(call("dev_tasks"))["result"]]
            self.assertEqual(ready(), [first])
            self.assertTrue(success(call("dev_task_dependency", **pair, operation="remove"))["changed"])
            self.assertTrue(success(call("dev_task_dependency", **pair))["changed"])
            closed = success(call("dev_task_complete", task_id=first, **CAS, reason="done"))
            self.assertEqual(closed["task"]["notes"], "step 1\ndone")
            self.assertEqual(ready(), [second])
            self.assertEqual(len(success(call("dev_task_search", brief=True))["result"]), 2)
            with closing(sqlite3.connect(state / DB)) as db:
                db.execute("INSERT INTO workflow_runs(id,status,payload) VALUES(?,?,?)",
                           ("a" * 32, "verified", json.dumps({"workspace_id": wid, "request_key": "beads:" + second,
                                                             "beads_task": second})))
                db.commit()
            linked = success(call("dev_task_search", query="child"))["result"]
            self.assertEqual(linked[0]["run"], {"id": "a" * 32, "status": "verified"})
            self.assertTrue(call("dev_task_complete", task_id=second, **CAS, reason="invalid")["isError"])
            self.assertEqual(ready(), [second])



    def test_owner_locks_two_processes_and_no_json_fallback(self):
        with owner(self.bd) as (root, state, wid, env), connection(env) as one, connection(env) as two:
            token = success(one("dev_session_open"))["session_token"]
            self.assertTrue(two("dev_task_create", workspace_id=wid, session_token=token, **CREATE)["isError"])
            self.assertFalse((state / f"beads-{wid}.lock").exists())
            new = success(one("dev_task_create", workspace_id=wid, **CREATE))
            key = new["task"]["id"]
            edit = dict(workspace_id=wid, task_id=key, **CAS, expected_notes_sha256=EMPTY, append_notes="one")
            with locked(state / f"beads-{wid}.lock"):
                self.assertTrue(two("dev_task_update", **edit)["isError"])
                self.assertTrue(one("dev_tasks", workspace_id=wid)["isError"])
            with locked(state / f"beads-{wid}.lock", fcntl.LOCK_SH):
                self.assertTrue(two("dev_task_update", **edit)["isError"])
                self.assertEqual(success(one("dev_tasks", workspace_id=wid))["result"][0]["id"], key)
            self.assertTrue(success(one("dev_task_update", **edit))["changed"])
            self.assertTrue(two("dev_task_update", **(edit | {"append_notes": "two"}))["isError"])
            self.assertEqual(success(two("dev_context", workspace_id=wid, target=key))["task"]["notes"], "one")
            store = state / "beads" / wid
            outside = Path(env["HOME"]) / "outside"
            outside.write_text("unchanged")
            for link in (lambda p: p.symlink_to(outside), lambda p: p.hardlink_to(outside)):
                bad = store / "untrusted"
                link(bad)
                self.assertTrue(one("dev_tasks", workspace_id=wid)["isError"])
                bad.unlink()
            self.assertEqual(outside.read_text(), "unchanged")
            (store / "issues.json").write_text("[]")
            self.assertTrue(one("dev_tasks", workspace_id=wid)["isError"])
            self.assertTrue(two("dev_task_create", workspace_id=wid, **CREATE)["isError"])
            (store / "issues.json").unlink()
            receipt = state / f"beads-{wid}.ready"
            receipt.chmod(0o400)
            self.assertTrue(one("dev_tasks", workspace_id=wid)["isError"])
            receipt.unlink()
            self.assertTrue(one("dev_task_create", workspace_id=wid, **CREATE)["isError"])

    def test_two_native_exports_keep_exact_registered_roots(self):
        with owner(self.bd) as (root, state, wid, env), connection(env) as call:
            def action(op, **args):
                return call("lab_backup", action=op, **args)

            beta = success(call("workspace_list"))["result"][1]
            self.assertEqual(beta["name"], "beta")
            for key, title in ((wid, "alpha"), (beta["id"], "beta")):
                success(call("dev_task_create", workspace_id=key, **(CREATE | {"title": title})))
            selected = success(action("create"))
            before = state.stat().st_ino
            manifest = success(action("verify"))
            self.assertEqual(set(manifest["beads_stores"]), {wid, beta["id"]})
            self.assertEqual(backup.verify_backup(Path(selected["path"])), manifest)
            changed = root / "workspaces" / "renamed"
            changed.mkdir()

            def repoint(path):
                with closing(sqlite3.connect(state / DB)) as db:
                    db.execute("UPDATE workspaces SET root_path=? WHERE id=?", (str(path), beta["id"]))
                    db.commit()

            repoint(changed)
            self.assertTrue(action("restore", confirmed=True, reference=selected["id"])["isError"])
            self.assertEqual(state.stat().st_ino, before)
            repoint(beta["path"])
            done = success(action("restore", confirmed=True, reference=selected["id"]))
            self.assertEqual(Path(done["previous_state"]).stat().st_ino, before)
            for key, title in ((wid, "alpha"), (beta["id"], "beta")):
                self.assertEqual(success(call("dev_tasks", workspace_id=key))["result"][0]["title"], title)

    def test_native_export_restore_and_failed_stage(self):
        with owner(self.bd) as (root, state, wid, env), connection(env) as call:
            def action(op, **args):
                return call("lab_backup", action=op, **args)
            def titles():
                return {row["title"] for row in success(call("dev_tasks", workspace_id=wid))["result"]}
            success(call("dev_task_create", workspace_id=wid, **CREATE))
            run, cbm = state / "runs", state / "codebase-memory"
            for d in (run, cbm, cbm / "runtime"):
                d.mkdir(mode=0o700)
                (d / "entry").write_text("old")
            before = state.stat().st_ino
            with locked(state / f"beads-{wid}.lock"):
                self.assertTrue(action("create")["isError"])
            self.assertFalse(list((root / "backups").iterdir()))
            saved = success(action("create"))
            bundle = Path(saved["path"])
            self.assertFalse((bundle / "state/beads").exists())
            self.assertFalse((bundle / "codebase-memory/runtime").exists())
            verified = success(action("verify", reference=saved["id"]))
            self.assertEqual(backup.verify_backup(bundle), verified)
            self.assertEqual(list(verified["beads_stores"]), [wid])
            self.assertEqual(len(verified["beads_export_skipped"]), 1)
            listing = success(action("list"))["backups"]
            self.assertEqual(listing[0]["id"], saved["id"])
            self.assertEqual(listing[0]["beads_stores"], 1)
            success(call("dev_task_create", workspace_id=wid, title="after", description="second",
                         idempotency_key="native-retry-three"))
            for d in (run, cbm):
                (d / "entry").write_text("new")
                (d / "extra").write_text("stale")
            self.assertEqual(titles(), {"--help", "after"})
            cbm_entry = bundle / "codebase-memory/entry"
            cbm_entry.write_text("changed")
            self.assertTrue(action("restore", reference=saved["id"], confirmed=True)["isError"])
            self.assertEqual(state.stat().st_ino, before)
            cbm_entry.write_text("old")
            export = bundle / "beads" / wid
            data = next(p for p in export.rglob("*") if p.is_file() and p.stat().st_size)
            original = data.read_bytes()
            data.write_bytes(b"bad")
            self.assertTrue(action("verify")["isError"])
            self.assertTrue(action("restore", reference=saved["id"], confirmed=True)["isError"])
            data.write_bytes(original)
            # Even a new manifest with matching hashes cannot make a broken
            # Dolt export active. This exercises the real restore failure.
            good = export.rename(root / "saved-export")
            export.mkdir(mode=0o700)
            (export / "invalid").write_text("invalid")
            broken = verified | {"beads_files": {f"{wid}/invalid": hashlib.sha256(b"invalid").hexdigest()}}
            receipt = bundle / "manifest.json"
            receipt.write_text(json.dumps(broken))
            self.assertTrue(action("restore", reference=saved["id"], confirmed=True)["isError"])
            self.assertEqual(state.stat().st_ino, before)
            self.assertEqual(titles(), {"--help", "after"})
            self.assertFalse(list(root.glob("pre-restore-*")))
            shutil.rmtree(export)
            good.rename(export)
            receipt.write_text(json.dumps(verified))
            done = success(action("restore", reference=saved["id"], confirmed=True))
            self.assertEqual(Path(done["previous_state"]).stat().st_ino, before)
            self.assertEqual(titles(), {"--help"})
            for d in (run, cbm):
                self.assertEqual((d / "entry").read_text(), "old")
                self.assertFalse((d / "extra").exists())
            self.assertFalse((cbm / "runtime").exists())
            self.assertTrue((Path(done["previous_state"]) / "codebase-memory/extra").is_file())
            self.assertEqual(success(action("verify")), verified)
            self.assertFalse((root / "state.restore-pending").exists())
            self.assertEqual(len(success(action("create"))["id"]), len(saved["id"]))


if __name__ == "__main__":
    unittest.main()
