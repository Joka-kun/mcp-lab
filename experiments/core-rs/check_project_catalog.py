"""Differential project discovery and transactions through both real MCP stdio entry points."""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from catalog_parity import PORTED_TOOLS, PROFILES, stdio
from check import CORE, RUST, SCHEMA_VERSION, SNAPSHOT, call_params, git, server
from mcp_lab.state import register_workspace

WRITABLE = "workspace-fixture-write.sqlite3"
DISCOVER = "project_discover"
ATTACH = "project_attach"


def error(name):
    return {"isError": True, "content": [{"text": f"Error executing tool {name}", "type": "text"}]}


def repo_at(base, path, *, object_format="sha1", commit=True):
    path.mkdir(parents=True)
    git(base, path, "init", "--quiet", f"--object-format={object_format}")
    if not commit:
        return None
    git(base, path, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "--quiet", "--allow-empty", "-m", "synthetic")
    env = {"HOME": str(base), "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    return subprocess.check_output(["git", "-C", path, "rev-parse", "HEAD"], env=env, timeout=5,
                                   text=True).strip()


@contextmanager
def catalog_fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-catalog-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source, fixture = base / "registry", base / "fixture"
        fixture.mkdir(mode=0o700)
        catalog = fixture / "catalog"
        paths = {key: catalog / rel for key, rel in {
            "new": "Straße", "existing": "Group/Existing", "unborn": "unborn", "rollback": "Rollback",
            "deep": "Group/Inner/Too deep", "hidden": ".hidden", "plain": "Plain",
            "worktree": "Worktree", "alias": "Alias",
        }.items()}
        paths["outside"] = base / "Outside"
        heads = {key: repo_at(base, paths[key], object_format="sha256" if key == "existing" else "sha1",
                              commit=key not in {"unborn", "deep", "hidden", "outside"})
                 for key in ("new", "existing", "unborn", "rollback", "deep", "hidden", "outside")}
        paths["plain"].mkdir()
        paths["alias"].symlink_to(paths["new"], target_is_directory=True)
        paths["worktree"].mkdir()
        (paths["worktree"] / ".git").write_text(f"gitdir: {paths['outside'] / '.git'}\n")

        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(source)}):
            existing_id = register_workspace("Existing workspace label", paths["existing"]).id
        source_db = source / "state.sqlite3"
        with closing(sqlite3.connect(source_db)) as db:
            if db.execute("PRAGMA user_version").fetchone() != (SCHEMA_VERSION,):
                raise AssertionError(f"not a real SQLite v{SCHEMA_VERSION} fixture")
            db.execute("""
                CREATE TRIGGER reject_fixture_attach BEFORE INSERT ON projects
                WHEN NEW.name = 'Injected fail'
                BEGIN SELECT RAISE(ABORT, 'fixture rollback'); END
            """)
            db.commit()
        for filename in (SNAPSHOT, WRITABLE):
            dest = fixture / filename
            shutil.copyfile(source_db, dest)
            dest.chmod(0o600)
        shared = {"HOME": str(base), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}
        py = shared | {"MCP_LAB_STATE_DIR": str(source), "MCP_LAB_PROJECTS_ROOT": str(catalog)}
        rust = shared | {"MCP_LAB_STATE_DIR": str(base / "must-not-open"), "MCP_LAB_SPIKE_DIR": str(fixture),
                         "MCP_LAB_SPIKE_WRITABLE": "1"}
        yield base, py, rust, paths, heads, existing_id, source_db, fixture


def call(session, name, arguments=None):
    return session.request("tools/call", call_params(name, arguments))


def attachment(path, name="Café Straße"):
    return {"name": name, "path": str(path)}


def rows(reply):
    return reply["structuredContent"]["result"]


def result_rows(value):
    """Durable data only, read by an independent SQLite client after tool return."""
    with closing(sqlite3.connect(f"{value.as_uri()}?mode=ro", uri=True)) as db:
        return {
            "workspaces": db.execute("SELECT id, name, name_key, root_path, created_at FROM workspaces ORDER BY root_path").fetchall(),
            "projects": db.execute("""
                SELECT p.id, p.name, w.root_path, p.repository, p.remote, p.workspace_id
                FROM projects AS p JOIN workspaces AS w ON w.id = p.workspace_id ORDER BY w.root_path
            """).fetchall(),
            "bindings": db.execute("""
                SELECT w.root_path, b.git_anchor
                FROM workspace_bindings b JOIN workspaces w ON w.id = b.workspace_id ORDER BY w.root_path
            """).fetchall(),
            "integrity": db.execute("PRAGMA integrity_check").fetchall(),
            "foreign_keys": db.execute("PRAGMA foreign_key_check").fetchall(),
        }


class ProjectCatalogParity(unittest.TestCase):
    def assert_uuid(self, value):
        self.assertEqual(UUID(value).version, 4)
        self.assertEqual(str(UUID(value)), value)

    def verify_state(self, value, paths, heads, existing_id, *, after):
        self.assertEqual(value["integrity"], [("ok",)])
        self.assertEqual(value["foreign_keys"], [])
        work = {path: (identifier, name, key, created_at)
                for identifier, name, key, path, created_at in value["workspaces"]}
        projects = {path: (identifier, name, repository, remote, workspace)
                    for identifier, name, path, repository, remote, workspace in value["projects"]}
        existing = str(paths["existing"])
        self.assertEqual(work[existing][:3], (existing_id, "Existing workspace label", "existing workspace label"))
        if not after:
            self.assertEqual(list(work), [existing])
            self.assertEqual(projects, {})
            self.assertEqual(value["bindings"], [])
            return {}

        self.assertEqual(set(work), {str(paths[k]) for k in ("existing", "new", "unborn", "rollback")})
        self.assertEqual(set(projects), set(work))
        self.assertEqual(dict(value["bindings"]), {str(paths[k]): heads[k] for k in ("existing", "new", "rollback")})
        aliases = {}
        for key, expected_name, workspace_name in [
            ("existing", "Existing connection", "Existing workspace label"),
            ("new", "Café Straße", "Café Straße"),
            ("unborn", "Empty checkout", "Empty checkout"),
            ("rollback", "Recovered project", "Recovered project"),
        ]:
            path = str(paths[key])
            workspace_id, label, name_key, created = work[path]
            project_id, name, repository, remote, associated = projects[path]
            self.assertEqual((name, label, name_key, repository, remote, associated),
                             (expected_name, workspace_name, workspace_name.casefold(), None, None, workspace_id))
            self.assert_uuid(project_id)
            aliases[project_id] = f"project:{key}"
            if key != "existing":
                self.assert_uuid(workspace_id)
                timestamp = datetime.fromisoformat(created)
                self.assertEqual(created, timestamp.isoformat(timespec="seconds"))
                self.assertTrue(created.endswith("+00:00"))
                self.assertLess(abs((datetime.now(timezone.utc) - timestamp).total_seconds()), 60)
                aliases[workspace_id] = f"workspace:{key}"
                aliases[workspace_id[:8]] = f"short:{key}"
                # Timestamps can coincide; normalize only new workspace row fields.
        return aliases

    def normalize(self, transcript, aliases):
        normalized = []
        for method, answer in transcript:
            answer = json.loads(json.dumps(answer))
            value = answer.get("structuredContent", {})
            if method == "workspace_list":
                for row in value.get("result", []):
                    if row["id"] in aliases:
                        text_block = next(block for block in answer["content"] if json.loads(block["text"]) == row)
                        old = row["created_at"]
                        text_block["text"] = text_block["text"].replace(f'"created_at": "{old}"',
                                                                       '"created_at": "<new UTC second>"')
                        row["created_at"] = "<new UTC second>"
            wire = json.dumps(answer, ensure_ascii=False)
            for original, replacement in sorted(aliases.items(), key=lambda item: -len(item[0])):
                wire = wire.replace(original, replacement)
            normalized.append((method, json.loads(wire)))
        return normalized

    def exercise(self, command, kind, env, database, profile, paths, heads, existing_id):
        transcript = []
        with server(kind, env, command, stderr=subprocess.DEVNULL) as (session, info):
            self.assertEqual(info["tools"], 89 if kind == "core" else len(PORTED_TOOLS))

            def record(name, arguments=None, *, failed=False):
                reply = call(session, name, arguments)
                if failed:
                    self.assertEqual(reply, error(name))
                else:
                    self.assertFalse(reply["isError"], (name, arguments, reply))
                transcript.append((name, reply))
                return reply

            before = result_rows(database)
            self.verify_state(before, paths, heads, existing_id, after=False)
            old_discover = rows(record(DISCOVER))
            self.assertEqual([p["path"] for p in old_discover],
                             sorted(str(paths[k]) for k in ("existing", "new", "unborn", "rollback")))
            self.assertEqual(rows(record(DISCOVER, {"query": " \u001cSTRASSE "}))[0]["name"], "Straße")
            self.assertEqual(rows(record(DISCOVER, {"query": "MISSING"})), [])
            record(DISCOVER, {"query": "ü" * 161}, failed=True)
            record("workspace_list")
            record("project_list")
            if profile == "read_only":
                record(ATTACH, attachment(paths["new"]), failed=True)
                self.assertEqual(result_rows(database), before)
                return self.normalize(transcript, {})

            args = attachment(paths["new"], "  Cafe\u0301 Straße  ")
            project = record(ATTACH, args)["structuredContent"]
            self.assertEqual(project["name"], "Café Straße")
            same = record(ATTACH, attachment(paths["new"], "CAFÉ STRASSE"))["structuredContent"]
            self.assertEqual(same, project)
            existing = record(ATTACH, attachment(paths["existing"], "Existing connection"))["structuredContent"]
            self.assertEqual(existing["workspace_id"], existing_id)
            unborn = record(ATTACH, attachment(paths["unborn"], "Empty checkout"))["structuredContent"]
            self.assertEqual(unborn["mode"], "local")
            before_failures = result_rows(database)
            cases = [
                attachment(paths["new"], "Conflicting name"),
                attachment(paths["rollback"], "CAFÉ STRASSE"),  # duplicate workspace name on a different path
                attachment(paths["rollback"], "Injected fail"),  # trigger fires after workspace and HEAD insert
                attachment(paths["rollback"], "Invalid\u0000name"),
                attachment(paths["rollback"], "é" * 81),
                attachment(paths["alias"]),
                attachment(paths["hidden"]),
                attachment(paths["deep"]),
                attachment(paths["worktree"]),
                attachment(paths["outside"]),
                attachment(paths["plain"]),
                attachment(paths["new"].parent / ".." / "catalog" / "Straße"),
            ]
            for arguments in cases:
                with self.subTest(case=arguments):
                    record(ATTACH, arguments, failed=True)
                    self.assertEqual(result_rows(database), before_failures)
            # Python's SDK includes detailed Pydantic diagnostics (even the
            # invalid value). The experiment deliberately suppresses that echo.
            for arguments in ({"name": "Missing path"}, {"name": "Invalid path", "path": 123}):
                reply = call(session, ATTACH, arguments)
                if kind == "core":
                    self.assertTrue(reply["isError"])
                    self.assertIn("validation error", reply["content"][0]["text"].lower())
                else:
                    self.assertEqual(reply, error(ATTACH))
                self.assertEqual(result_rows(database), before_failures)
            retried = record(ATTACH, attachment(paths["rollback"], "Recovered project"))["structuredContent"]
            visible = rows(record(DISCOVER, {"query": " CAFÉ STRASSE "}))
            self.assertEqual(visible, [{"name": "Café Straße", "path": str(paths["new"]),
                                        "project_id": project["id"], "workspace_id": project["workspace_id"]}])
            self.assertEqual(rows(record(DISCOVER, {"query": "connection"}))[0]["project_id"], existing["id"])
            self.assertEqual(rows(record("project_list")), [project, unborn, existing, retried])
            items = rows(record("workspace_list"))
            self.assertEqual([item["name"] for item in items],
                             ["Café Straße", "Empty checkout", "Existing workspace label", "Recovered project"])
            self.assertEqual([item["id"] for item in items], [project["workspace_id"], unborn["workspace_id"], existing_id, retried["workspace_id"]])
            aliases = self.verify_state(result_rows(database), paths, heads, existing_id, after=True)
        self.assertFalse(Path(f"{database}-journal").exists())
        return self.normalize(transcript, aliases)

    def test_real_stdio_three_profiles_transaction_and_durable_read_after_commit(self):
        for profile, flags in PROFILES.items():
            with self.subTest(profile=profile), catalog_fixture() as data:
                base, py, rust, paths, heads, existing_id, original, fixture = data
                immutable = (fixture / SNAPSHOT).read_bytes()
                writable = fixture / WRITABLE
                before_py = original.read_bytes()
                before_rust = writable.read_bytes()
                expectation = self.exercise([*CORE, *flags], "core", py, original, profile, paths, heads, existing_id)
                self.assertEqual(writable.read_bytes(), before_rust)
                actual = self.exercise([RUST, *flags], "rust", rust, writable, profile, paths, heads, existing_id)
                self.assertEqual(actual, expectation)
                self.assertEqual((fixture / SNAPSHOT).read_bytes(), immutable)
                self.assertFalse((base / "must-not-open").exists())
                if profile == "read_only":
                    self.assertEqual(original.read_bytes(), before_py)
                    self.assertEqual(writable.read_bytes(), before_rust)

    def test_missing_opt_in_links_and_private_flags_refuse_without_fallback(self):
        with catalog_fixture() as data:
            base, _, rust, paths, _, _, original, fixture = data
            snapshot = (fixture / SNAPSHOT).read_bytes()
            source = original.read_bytes()
            target = fixture / WRITABLE
            initial = target.read_bytes()
            opts = {key: value for key, value in rust.items() if key != "MCP_LAB_SPIKE_WRITABLE"}
            with server("rust", opts) as (session, _):
                self.assertEqual(call(session, ATTACH, attachment(paths["new"])), error(ATTACH))
                self.assertEqual(rows(call(session, "project_list")), [])
            self.assertEqual(target.read_bytes(), initial)
            self.assertEqual((fixture / SNAPSHOT).read_bytes(), snapshot)

            def refuse():
                with server("rust", rust) as (session, _):
                    self.assertEqual(call(session, ATTACH, attachment(paths["new"])), error(ATTACH))
                    self.assertTrue(call(session, "project_list")["isError"])

            target.unlink()
            refuse()
            self.assertFalse(target.exists(), "must not create a missing fixture")
            target.symlink_to(original)
            refuse()
            target.unlink()
            os.link(original, target)
            refuse()
            target.unlink()
            target.write_bytes(initial)
            target.chmod(0o644)
            refuse()
            target.chmod(0o600)
            sidecar = Path(f"{target}-journal")
            sidecar.symlink_to(original)
            refuse()
            self.assertTrue(sidecar.is_symlink())
            sidecar.unlink()
            with closing(sqlite3.connect(target)) as db:
                db.execute("PRAGMA user_version = 9")
            old_schema = target.read_bytes()
            refuse()
            self.assertEqual(target.read_bytes(), old_schema)
            target.write_bytes(initial)
            fixture.chmod(0o755)
            refuse()
            fixture.chmod(0o700)
            base.chmod(0o755)
            refuse()
            base.chmod(0o700)
            self.assertEqual(target.read_bytes(), initial)
            self.assertEqual(original.read_bytes(), source)
            self.assertEqual((fixture / SNAPSHOT).read_bytes(), snapshot)

            # A read-only profile refuses even with an invalid/missing fixture and extra input.
            with server("rust", rust | {"MCP_LAB_SPIKE_DIR": str(base / "absent")},
                        [RUST, "--read-only"]) as (session, _):
                self.assertEqual(call(session, ATTACH, attachment(paths["new"]) | {"unexpected": True}), error(ATTACH))
            self.assertFalse((base / "absent").exists())
            with server("rust", rust) as (session, _):
                reply = session.rpc("tools/call", call_params(ATTACH, attachment(paths["new"]) | {"unexpected": True}))
                self.assertEqual(reply["error"]["code"], -32602)
            self.assertEqual(target.read_bytes(), initial)

    def test_discovery_entry_budget_cannot_return_partial_results(self):
        with catalog_fixture() as data:
            _, py, rust, paths, _, _, _, _ = data
            for index in range(1024):
                (paths["new"].parent / f".counted-{index}").touch()
            for kind, env, command in (("core", py, CORE), ("rust", rust, [RUST])):
                with self.subTest(kind=kind), server(kind, env, command, stderr=subprocess.DEVNULL) as (session, _):
                    self.assertEqual(call(session, DISCOVER), error(DISCOVER))

    def test_git_that_depends_on_outside_config_is_excluded(self):
        with catalog_fixture() as data:
            base, py, rust, paths, _, _, _, fixture = data
            external = base / "external-test-gitconfig"
            external.write_text("[user]\n\tname = Synthetic name\n")
            git(base, paths["new"], "config", "include.path", str(external))
            with server("core", py, CORE, stderr=subprocess.DEVNULL) as (session, _):
                self.assertEqual(len(rows(call(session, DISCOVER, {"query": "strasse"}))), 1)
            database = fixture / WRITABLE
            initial = database.read_bytes()
            with server("rust", rust) as (session, _):
                self.assertEqual(rows(call(session, DISCOVER, {"query": "strasse"})), [])
                self.assertEqual(call(session, ATTACH, attachment(paths["new"])), error(ATTACH))
            self.assertEqual(database.read_bytes(), initial)
            self.assertEqual(external.read_text(), "[user]\n\tname = Synthetic name\n")

    def test_concurrent_attach_commits_one_identity_and_one_binding(self):
        with catalog_fixture() as data:
            _, _, rust, paths, heads, _, _, fixture = data
            database = fixture / WRITABLE
            args = attachment(paths["new"])
            with stdio([RUST], rust, 12) as (first, _), stdio([RUST, "--project-management"], rust, 12) as (second, _):
                for session in (first, second):
                    session.initialize("parallel-attach")
                    session.send("notifications/initialized", {})
                # Both real server processes attempt attachment while an independent
                # connection holds the write lock; neither may create a second identity.
                with closing(sqlite3.connect(database)) as blocker:
                    blocker.execute("BEGIN IMMEDIATE")
                    for session in (first, second):
                        session.seq += 1
                        session.send("tools/call", call_params(ATTACH, args), id=session.seq)
                    # Observe both actual SQLite opens before releasing the
                    # lock; an elapsed sleep alone wouldn't prove contention.
                    waiting = {first.process.pid, second.process.pid}
                    deadline = time.monotonic() + 3
                    while waiting and time.monotonic() < deadline:
                        for pid in list(waiting):
                            for fd in Path(f"/proc/{pid}/fd").iterdir():
                                try:
                                    opened = fd.readlink()
                                except FileNotFoundError:
                                    continue
                                if opened == database:
                                    waiting.remove(pid)
                                    break
                        time.sleep(0.01)
                    self.assertFalse(waiting, "both children must open the writable fixture while locked")
                    blocker.rollback()
                replies = []
                for session in (first, second):
                    message = session.read()
                    while message is not None and "method" in message:
                        session.notice(message)
                        message = session.read()
                    self.assertIsNotNone(message)
                    self.assertEqual(message["id"], session.seq)
                    self.assertFalse(message["result"]["isError"], message)
                    replies.append(message["result"])
                self.assertEqual(*replies)
                attached = replies[0]["structuredContent"]
                self.assertEqual(rows(call(second, "project_list")), [attached])
            durable = result_rows(database)
            self.assertEqual(len(durable["workspaces"]), 2)  # includes the pre-existing unrelated workspace
            self.assertEqual(durable["bindings"], [(str(paths["new"]), heads["new"])])
            self.assertEqual(durable["projects"], [
                (attached["id"], "Café Straße", str(paths["new"]), None, None, attached["workspace_id"]),
            ])
            self.assertEqual(durable["integrity"], [("ok",)])
            self.assertEqual(durable["foreign_keys"], [])
            self.assertFalse(Path(f"{database}-journal").exists())


    def test_merge_apply_rejects_stale_preview_and_recovers_exact_result_ref(self):
        with catalog_fixture() as data:
            base, _, rust, paths, _, _, _, fixture = data
            env = {
                "HOME": str(base),
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
            }
            with server("rust", rust) as (session, _):
                target = call(session, ATTACH, attachment(paths["new"], "Merge target"))
                source = call(session, ATTACH, attachment(paths["rollback"], "Merge source"))
                self.assertFalse(target["isError"], target)
                self.assertFalse(source["isError"], source)
                target_id = target["structuredContent"]["workspace_id"]
                source_id = source["structuredContent"]["workspace_id"]

                def preview(branch):
                    reply = call(session, "project_git_merge_preview", {
                        "target_workspace_id": target_id,
                        "source_workspace_id": source_id,
                        "branch": branch,
                    })
                    self.assertFalse(reply["isError"], reply)
                    return reply["structuredContent"]

                stale = preview("mcp-lab/stale-preview")
                git(
                    base, paths["new"],
                    "-c", "user.name=Fixture",
                    "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgSign=false",
                    "commit", "--quiet", "--allow-empty", "-m", "advance target",
                )
                rejected = call(session, "project_git_merge_apply", {
                    "plan_id": stale["plan_id"], "confirmed": True,
                })
                self.assertTrue(rejected["isError"], rejected)
                self.assertEqual(rejected, error("project_git_merge_apply"))
                stale_ref = subprocess.run(
                    ["git", "-C", str(paths["new"]), "show-ref", "--verify", "--quiet",
                     "refs/heads/mcp-lab/stale-preview"],
                    env=env, check=False, timeout=5,
                )
                self.assertNotEqual(stale_ref.returncode, 0)

                collision = preview("mcp-lab/collision")
                git(base, paths["new"], "branch", "mcp-lab/collision")
                before = subprocess.check_output(
                    ["git", "-C", str(paths["new"]), "rev-parse", "refs/heads/mcp-lab/collision"],
                    env=env, timeout=5, text=True,
                ).strip()
                collision_reply = call(session, "project_git_merge_apply", {
                    "plan_id": collision["plan_id"], "confirmed": True,
                })
                self.assertTrue(collision_reply["isError"], collision_reply)
                after = subprocess.check_output(
                    ["git", "-C", str(paths["new"]), "rev-parse", "refs/heads/mcp-lab/collision"],
                    env=env, timeout=5, text=True,
                ).strip()
                self.assertEqual(after, before)

                recovered = preview("mcp-lab/recovered")
                plan = recovered["plan"]
                target_head = plan["target_head"]
                commit = subprocess.check_output(
                    ["git", "-C", str(paths["new"]),
                     "-c", "user.name=Fixture",
                     "-c", "user.email=fixture@example.invalid",
                     "commit-tree", plan["result_tree"], "-p", target_head,
                     "-m", "MCP Lab: merge"],
                    env=env, timeout=5, text=True,
                ).strip()
                git(
                    base, paths["new"], "update-ref", "refs/heads/mcp-lab/recovered",
                    commit, "0" * len(target_head),
                )
                # Matching tree, parent and subject are not proof that this
                # branch was published by the current merge plan.
                foreign = call(session, "project_git_merge_apply", {
                    "plan_id": recovered["plan_id"], "confirmed": True,
                })
                self.assertTrue(foreign["isError"], foreign)
                plan_path = fixture / "git-merges" / f"{recovered['plan_id']}.json"
                saved = json.loads(plan_path.read_text())
                self.assertNotIn("prepared_commit", saved)
                # Simulate the durable intent written immediately before CAS,
                # including recovery after the preview's expiry.
                saved["prepared_commit"] = commit
                saved["expires_at"] = 0
                plan_path.write_text(json.dumps(saved))
                recovery = call(session, "project_git_merge_apply", {
                    "plan_id": recovered["plan_id"], "confirmed": True,
                })
                self.assertFalse(recovery["isError"], recovery)
                self.assertEqual(recovery["structuredContent"]["status"], "recovered")
                self.assertEqual(
                    recovery["structuredContent"]["receipt"]["commit_sha"], commit
                )
                repeated = call(session, "project_git_merge_apply", {
                    "plan_id": recovered["plan_id"], "confirmed": True,
                })
                self.assertFalse(repeated["isError"], repeated)
                self.assertEqual(repeated["structuredContent"]["status"], "existing")

                normal = preview("mcp-lab/created")
                created = call(session, "project_git_merge_apply", {
                    "plan_id": normal["plan_id"], "confirmed": True,
                })
                self.assertFalse(created["isError"], created)
                self.assertEqual(created["structuredContent"]["status"], "created")
                stored = json.loads((fixture / "git-merges" / f"{normal['plan_id']}.json").read_text())
                self.assertEqual(stored["prepared_commit"], created["structuredContent"]["receipt"]["commit_sha"])
                repeated = call(session, "project_git_merge_apply", {
                    "plan_id": normal["plan_id"], "confirmed": True,
                })
                self.assertFalse(repeated["isError"], repeated)
                self.assertEqual(repeated["structuredContent"]["status"], "existing")

    def test_move_rejects_nested_registered_workspace_and_linked_worktree(self):
        with catalog_fixture() as data:
            base, _, rust, paths, _, _, _, fixture = data
            nested = paths["new"] / "NestedWorkspace"
            repo_at(base, nested)
            database = fixture / WRITABLE
            with server("rust", rust) as (session, _):
                outer = call(session, ATTACH, attachment(paths["new"], "Move outer"))
                self.assertFalse(outer["isError"], outer)
                nested_attached = call(session, ATTACH, attachment(nested, "Nested workspace"))
                self.assertFalse(nested_attached["isError"], nested_attached)
                before = result_rows(database)
                reply = call(session, "project_move", {
                    "workspace_id": outer["structuredContent"]["workspace_id"],
                    "destination": "Group/MoveWithNested",
                    "confirmed": True,
                })
                self.assertTrue(reply["isError"], reply)
                self.assertTrue(paths["new"].is_dir())
                self.assertFalse((fixture / "catalog" / "Group" / "MoveWithNested").exists())
                self.assertEqual(result_rows(database), before)

        with catalog_fixture() as data:
            base, _, rust, paths, _, _, _, fixture = data
            database = fixture / WRITABLE
            with server("rust", rust) as (session, _):
                outer = call(session, ATTACH, attachment(paths["new"], "Move linked"))
                self.assertFalse(outer["isError"], outer)
                linked = fixture / "linked-worktree"
                git(base, paths["new"], "worktree", "add", "-b", "move-linked-test", str(linked))
                before = result_rows(database)
                reply = call(session, "project_move", {
                    "workspace_id": outer["structuredContent"]["workspace_id"],
                    "destination": "Group/MoveWithLinkedWorktree",
                    "confirmed": True,
                })
                self.assertTrue(reply["isError"], reply)
                self.assertTrue(paths["new"].is_dir())
                self.assertFalse((fixture / "catalog" / "Group" / "MoveWithLinkedWorktree").exists())
                self.assertEqual(result_rows(database), before)

    def test_existing_import_registers_project_and_anchor_atomically(self):
        with catalog_fixture() as data:
            base, _, rust, paths, _, _, _, fixture = data
            database = fixture / WRITABLE
            git(base, paths["outside"], "-c", "user.name=Fixture",
                "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgSign=false",
                "commit", "--quiet", "--allow-empty", "-m", "import source")
            recovered_path = fixture / "catalog" / "Group" / "RecoveredAfterCrash"
            shutil.copytree(paths["outside"], recovered_path)
            arguments = {"source": str(paths["outside"]),
                         "destination": "Group/RecoveredAfterCrash", "confirmed": True}
            before = result_rows(database)
            with server("rust", rust) as (session, _):
                # The existing project INSERT trigger proves the whole
                # registration rolls back; a pre-existing clone is preserved.
                failed = call(session, "project_import", arguments | {"name": "Injected fail"})
                self.assertTrue(failed["isError"], failed)
                self.assertEqual(result_rows(database), before)
                self.assertTrue((recovered_path / ".git").is_dir())
                # A retry after publish must attach workspace, project and anchor.
                args = arguments | {"name": "Recovered after crash"}
                recovered = call(session, "project_import", args)
                self.assertFalse(recovered["isError"], recovered)
                self.assertEqual(recovered["structuredContent"]["status"], "existing")
                recovered_id = recovered["structuredContent"]["workspace_id"]
                recovered_state = result_rows(database)
                self.assertIn(("Recovered after crash", str(recovered_path), None, None, recovered_id),
                              [row[1:] for row in recovered_state["projects"]])
                head = subprocess.check_output(
                    ["git", "-C", str(recovered_path), "rev-parse", "HEAD"], text=True
                ).strip()
                self.assertIn((str(recovered_path), head), recovered_state["bindings"])
                self.assertEqual(recovered_state["integrity"], [("ok",)])
                self.assertEqual(recovered_state["foreign_keys"], [])
                self.assertEqual(call(session, "project_import", args), recovered)
                self.assertEqual(result_rows(database), recovered_state)

    def test_import_and_move_reject_traversal_and_symlink_parents(self):
        with catalog_fixture() as data:
            base, _, rust, paths, _, _, _, fixture = data
            catalog = fixture / "catalog"
            (catalog / "escape").symlink_to(paths["outside"], target_is_directory=True)
            escaped_import = base / "escaped-import"
            escaped_move = base / "escaped-move"
            database = fixture / WRITABLE
            # Use real content to prove checkout, not just receipt creation.
            (paths["outside"] / "payload.txt").write_text("fixture content\n", encoding="utf-8")
            git(base, paths["outside"], "add", "payload.txt")
            git(base, paths["outside"], "-c", "user.name=Fixture",
                "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgSign=false",
                "commit", "--quiet", "-m", "import source")

            with server("rust", rust) as (session, _):
                before = result_rows(database)
                source_alias = base / "source-alias"
                source_alias.symlink_to(paths["outside"], target_is_directory=True)
                for source in (source_alias, base.parent):
                    rejected = call(session, "project_import", {
                        "name": "Invalid source", "source": str(source),
                        "destination": "Uncreated/Rejected", "confirmed": True,
                    })
                    self.assertTrue(rejected["isError"], rejected)
                    self.assertFalse((catalog / "Uncreated").exists())
                    self.assertEqual(result_rows(database), before)
                stale_staging = catalog / "Group" / (".mcp-import-" + "a" * 32)
                stale_staging.mkdir()
                (stale_staging / "partial").write_text("incomplete clone", encoding="utf-8")
                for destination in ("../../escaped-import/Imported", "escape"):
                    reply = call(session, "project_import", {
                        "name": "Escaped import",
                        "source": str(paths["outside"]),
                        "destination": destination,
                        "confirmed": True,
                    })
                    self.assertTrue(reply["isError"], (destination, reply))
                    self.assertEqual(result_rows(database), before)
                self.assertFalse(escaped_import.exists())

                failed_import = call(session, "project_import", {
                    "name": "Injected fail",
                    "source": str(paths["outside"]),
                    "destination": "Group/ImportFailure",
                    "confirmed": True,
                })
                self.assertTrue(failed_import["isError"])
                self.assertEqual(result_rows(database), before)
                self.assertFalse((catalog / "Group" / "ImportFailure").exists())
                self.assertFalse(stale_staging.exists())
                self.assertFalse(any(
                    entry.name.startswith(".mcp-import-")
                    for entry in (catalog / "Group").iterdir()
                ))

                imported = call(session, "project_import", {
                    "name": "Safe imported project",
                    "source": str(paths["outside"]),
                    "destination": "Group/Imported",
                    "confirmed": True,
                })
                self.assertFalse(imported["isError"], imported)
                self.assertTrue((catalog / "Group" / "Imported" / ".git").is_dir())
                clone = catalog / "Group" / "Imported"
                self.assertEqual((clone / "payload.txt").read_text(encoding="utf-8"), "fixture content\n")
                self.assertEqual(subprocess.check_output(
                    ["git", "-C", str(clone), "remote", "get-url", "origin"], text=True
                ).strip(), str(paths["outside"]))
                self.assertEqual((paths["outside"] / "payload.txt").read_text(encoding="utf-8"),
                                 "fixture content\n")
                imported_id = imported["structuredContent"]["workspace_id"]
                imported_path = str(catalog / "Group" / "Imported")
                imported_state = result_rows(database)
                self.assertIn(("Safe imported project", imported_path, None, None, imported_id),
                              [row[1:] for row in imported_state["projects"]])
                self.assertTrue(any(path == imported_path and anchor
                                    for path, anchor in imported_state["bindings"]))

                attached = call(session, ATTACH, attachment(paths["new"], "Move source"))
                self.assertFalse(attached["isError"], attached)
                workspace_id = attached["structuredContent"]["workspace_id"]
                before_move = result_rows(database)
                for destination in ("../../escaped-move", "escape/Moved"):
                    reply = call(session, "project_move", {
                        "workspace_id": workspace_id,
                        "destination": destination,
                        "confirmed": True,
                    })
                    self.assertTrue(reply["isError"], (destination, reply))
                    self.assertTrue(paths["new"].is_dir())
                    self.assertEqual(result_rows(database), before_move)
                self.assertFalse(escaped_move.exists())
                self.assertFalse((paths["outside"] / "Moved").exists())

                failure_path = catalog / "Group" / "MoveFailure"
                with closing(sqlite3.connect(database)) as db:
                    db.execute(f"""
                        CREATE TRIGGER reject_move BEFORE UPDATE OF root_path ON workspaces
                        WHEN OLD.id = '{workspace_id}'
                        BEGIN SELECT RAISE(ABORT, 'fixture move rollback'); END
                    """)
                    db.commit()
                failed_move = call(session, "project_move", {
                    "workspace_id": workspace_id,
                    "destination": "Group/MoveFailure",
                    "confirmed": True,
                })
                self.assertTrue(failed_move["isError"], failed_move)
                self.assertTrue(paths["new"].is_dir())
                self.assertFalse(failure_path.exists())
                self.assertEqual(result_rows(database), before_move)
                with closing(sqlite3.connect(database)) as db:
                    db.execute("DROP TRIGGER reject_move")
                    db.commit()

                moved = call(session, "project_move", {
                    "workspace_id": workspace_id,
                    "destination": "Group/Moved",
                    "confirmed": True,
                })
                self.assertFalse(moved["isError"], moved)
                self.assertFalse(paths["new"].exists())
                self.assertTrue((catalog / "Group" / "Moved" / ".git").is_dir())
                self.assertEqual(moved["structuredContent"]["workspace_id"], workspace_id)



if __name__ == "__main__":
    unittest.main()
