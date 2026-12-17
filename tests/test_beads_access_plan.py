from __future__ import annotations
import os
import tempfile
import unittest
from pathlib import Path
from scripts.plan_beads_access import plan_access


@unittest.skipIf(os.getuid() == 0 or os.getgid() == 0, "non-root fixture required")
class AccessPlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.catalog = self.root / "projects"
        self.catalog.mkdir()
        self.access = self.root / "mapped"
        self.a = self.workspace("a", "00000000-0000-4000-8000-000000000001")
        self.b = self.workspace("nested/b", "00000000-0000-4000-8000-000000000002")

    def workspace(self, name, key):
        p = self.catalog / name
        p.mkdir(parents=True)
        return {"id": key, "path": str(p)}

    def store(self, row):
        root = Path(row["path"])
        store = root / ".beads"
        store.mkdir(mode=0o700)
        (store / "embeddeddolt").mkdir(mode=0o700)
        for p in (store / "config.yaml", store / "embeddeddolt.gate.lock",
                  root / ".beads.gate.lock"):
            p.touch(mode=0o600)
        return store

    def plan(self, rows):
        return plan_access(rows, self.catalog, self.access,
                           uid=os.getuid(), gid=os.getgid())

    def test_multiple_stores_minimal_writable_mounts(self):
        self.store(self.a)
        self.store(self.b)
        result = self.plan([self.b, self.a])
        self.assertEqual(result, self.plan([self.a, self.b]))
        self.assertEqual(len(result["host_mounts"]), 4)
        volumes = result["compose"]["services"]["mcp"]["volumes"]
        self.assertEqual(len(volumes), 8)
        self.assertEqual(sum(not v["read_only"] for v in volumes), 6)
        self.assertEqual(len({v["target"] for v in volumes}), 8)
        self.assertTrue(all(not v["bind"]["create_host_path"] for v in volumes))
        self.assertTrue(all(v["target"].endswith((".beads", "embeddeddolt", ".gate.lock"))
                            for v in volumes))
        self.assertFalse(self.access.exists())

    def test_skip_missing_and_outside(self):
        self.store(self.a)
        outside = {"id": "00000000-0000-4000-8000-000000000003",
                   "path": str(self.root / "outside")}
        result = self.plan([self.a, self.b, outside])
        self.assertEqual({x["reason"] for x in result["skipped"]},
                         {"no_local_store", "outside_catalog"})
        self.assertFalse((Path(self.b["path"]) / ".beads").exists())

    def test_reject_duplicate_and_symlink(self):
        self.store(self.a)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.plan([self.a, self.a])
        (Path(self.b["path"]) / ".beads").symlink_to(Path(self.a["path"]) / ".beads")
        with self.assertRaises(ValueError):
            self.plan([self.b])

    def test_reject_incomplete_or_unsafe_store(self):
        store = self.store(self.a)
        gate = store / "embeddeddolt.gate.lock"
        gate.unlink()
        with self.assertRaises(FileNotFoundError):
            self.plan([self.a])
        gate.touch(mode=0o600)
        gate.chmod(0o666)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.plan([self.a])

    def test_reject_symlinked_workspace_and_access_overlap(self):
        self.store(self.a)
        alias = self.catalog / "alias"
        alias.symlink_to(Path(self.a["path"]))
        row = dict(self.b, path=str(alias))
        with self.assertRaisesRegex(ValueError, "noncanonical"):
            self.plan([row])
        with self.assertRaisesRegex(ValueError, "outside"):
            plan_access([self.a], self.catalog, self.catalog / "mapped",
                        uid=os.getuid(), gid=os.getgid())

    def test_reject_hardlinked_gate_and_wrong_owner(self):
        store = self.store(self.a)
        gate = store / "embeddeddolt.gate.lock"
        os.link(gate, self.root / "alias")
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.plan([self.a])
        with self.assertRaisesRegex(ValueError, "owner"):
            plan_access([self.a], self.catalog, self.access,
                        uid=os.getuid()+1, gid=os.getgid())

    def backup(self, store):
        (store / "backup").mkdir(mode=0o700)
        (store / "backup.lock").touch(mode=0o600)
        (store / "dolt-backup.json").touch(mode=0o600)

    def test_prepared_backup_artifacts_get_writable_mounts(self):
        self.backup(self.store(self.a))
        self.store(self.b)
        result = self.plan([self.a, self.b])
        volumes = result["compose"]["services"]["mcp"]["volumes"]
        self.assertEqual(len(volumes), 11)
        self.assertEqual(sum(not v["read_only"] for v in volumes), 9)
        self.assertEqual({x["workspace_id"]: x["backup_ready"] for x in result["workspaces"]},
                         {"00000000-0000-4000-8000-000000000001": True,
                          "00000000-0000-4000-8000-000000000002": False})
        backup_targets = {v["target"] for v in volumes
                          if v["target"].endswith(("backup", "backup.lock", "dolt-backup.json"))}
        self.assertEqual(len(backup_targets), 3)
        self.assertTrue(all(not v["bind"]["create_host_path"] for v in volumes))

    def test_reject_unsafe_or_symlinked_backup_artifacts(self):
        store = self.store(self.a)
        self.backup(store)
        (store / "backup.lock").chmod(0o666)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.plan([self.a])
        (store / "backup.lock").chmod(0o600)
        pointer = store.parent / "dolt.json"
        pointer.touch(mode=0o600)
        (store / "dolt-backup.json").unlink()
        (store / "dolt-backup.json").symlink_to(pointer)
        with self.assertRaises(ValueError):
            self.plan([self.a])
