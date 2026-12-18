"""Differential stdio for metadata presence and access on a closed v10 fixture."""

from contextlib import ExitStack, closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp_lab.state import register_workspace

from catalog_parity import PROFILES
from check import CORE, ROOT, RUST, SNAPSHOT, server
from check_project_catalog import call


TOOL = "workspace_metadata_status"
SECRET = "fixture-secret-not-a-native-command"
GENERIC = f"Error executing tool {TOOL}"


def mkdir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def local_beads(root):
    store = mkdir(root / ".beads")
    config = store / "config.yaml"
    config.write_text(SECRET, encoding="utf-8")
    config.chmod(0o600)
    mkdir(store / "embeddeddolt")
    return store


def local_specs(root):
    store = mkdir(root / "openspec")
    mkdir(store / "changes")
    mkdir(store / "specs")
    return store


def external_beads(state, wid):
    store = mkdir(mkdir(state / "beads") / wid)
    config = store / "config.yaml"
    config.write_text(SECRET, encoding="utf-8")
    config.chmod(0o600)
    mkdir(store / "embeddeddolt")
    return store


def external_specs(state, wid, *, bound=True, complete=True):
    store = mkdir(mkdir(state / "specs") / wid)
    local_specs(store)
    if complete:
        mkdir(store / ".git")
    if bound:
        with closing(sqlite3.connect(state / "state.sqlite3")) as conn:
            conn.execute("INSERT INTO workspace_bindings(workspace_id,private_specs) VALUES (?,1)", (wid,))
            conn.commit()
    return store


@contextmanager
def fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-metadata-", dir="/tmp") as tmp:
        base = Path(tmp)
        state = mkdir(base / "registry")
        py_env = {
            "HOME": tmp, "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(state),
            "MCP_LAB_BROKER_SOCKET": str(base / "must-not-query-broker.sock"), "PYTHONDONTWRITEBYTECODE": "1",
        }
        rs_env = py_env | {
            "MCP_LAB_SPIKE_DIR": str(state),
            "MCP_LAB_STATE_DIR": str(base / "must-not-create-registry"),
            "MCP_LAB_SPIKE_WRITABLE": "1",  # metadata must not open even an opted-in write adapter
        }
        def register(name, *, outside=False):
            source = mkdir((base if outside else state / "checkouts") / name)
            with patch.dict(os.environ, py_env, clear=True):
                return source, register_workspace(name, source).id

        def snapshot():
            registry = state / "state.sqlite3"
            for suffix in ("-wal", "-shm", "-journal"):
                assert not Path(str(registry) + suffix).exists(), "synthetic Python DB not closed"
            shutil.copyfile(registry, state / SNAPSHOT)
            (state / SNAPSHOT).chmod(0o600)
            # If opened, the distinct write fixture or its sidecars would
            # produce different behavior. The status route never opens it.
            write_state = state / "workspace-fixture-write.sqlite3"
            write_state.touch(mode=0o600)
            write_state.write_bytes(b"not an SQLite database")

        yield base, state, py_env, rs_env, register, snapshot
        assert not (base / "must-not-create-registry").exists()


def path_footprint(path):
    """No reads of metadata contents, even synthetic; compare paths and inode metadata."""
    rows = {}
    def traverse(item):
        info = item.lstat()
        rows[str(item.relative_to(path))] = (
            info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns,
        )
        if stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_IRUSR and info.st_mode & stat.S_IXUSR:
            for child in item.iterdir():
                traverse(child)
    traverse(path)
    return rows


def read_only_command(command, base, workspace):
    """Only for this test: make just the synthetic metadata paths kernel read-only."""
    bwrap = Path("/usr/bin/bwrap")
    assert bwrap.is_file()
    base_python = Path(sys.base_prefix).resolve()
    venv = Path(sys.prefix).resolve()
    assert base_python != venv
    args = [
        bwrap, "--unshare-all", "--unshare-net", "--new-session", "--die-with-parent",
        "--uid", "0", "--gid", "0", "--cap-drop", "ALL",
        "--dev", "/dev", "--proc", "/proc", "--perms", "1777", "--size", "25165824",
        "--tmpfs", "/tmp", "--bind", base, base,
        "--ro-bind", "/usr/lib", "/usr/lib",
    ]
    for name in ("/lib", "/lib64", "/usr/lib64"):
        path = Path(name)
        if path.is_symlink():
            args += ["--symlink", os.readlink(path), path]
        elif path.is_dir():
            args += ["--ro-bind", path, path]
    for path in (base_python, venv, ROOT / "src", ROOT / "pyproject.toml", ROOT / "versions"):
        args += ["--ro-bind", path, path]
    for name in (".beads", "openspec"):
        target = workspace / name
        args += ["--ro-bind", target, target]
    if Path(command[0]) == RUST:
        args += ["--ro-bind", RUST.resolve(), "/native-core"]
        command = ["/native-core", *command[1:]]
    return [*args, "--chdir", base, "--", *command]


class MetadataStatus(unittest.TestCase):
    @contextmanager
    def paired(self, python_env, rust_env, flags, wrap=None):
        with ExitStack() as stack:
            py_cmd, rs_cmd = [*CORE, *flags], [RUST, *flags]
            if wrap is not None:
                py_cmd, rs_cmd = wrap(py_cmd), wrap(rs_cmd)
            py, _ = stack.enter_context(server("core", python_env, py_cmd, stderr=None if wrap else subprocess.DEVNULL))
            rs, _ = stack.enter_context(server("rust", rust_env, rs_cmd, stderr=None if wrap else subprocess.DEVNULL))
            yield py, rs

    def pair(self, py, rs, wid, expected, **extra):
        args = {"workspace_id": wid, **extra}
        python, rust = call(py, TOOL, args), call(rs, TOOL, args)
        self.assertEqual(python, rust)  # includes order and optional fields in text, not just JSON
        self.assertFalse(rust["isError"], rust)
        self.assertEqual(len(rust["content"]), 1)
        self.assertEqual(json.loads(rust["content"][0]["text"]), rust["structuredContent"])
        self.assertNotIn(SECRET, rust["content"][0]["text"])
        result = rust["structuredContent"]
        self.assertEqual(result["workspace_id"], wid)
        beads, specs = result["beads"], result["openspec"]
        self.assertEqual((beads["location"], beads["status"], specs["location"],
                          specs["status"], specs["readable"]), expected)
        return beads, specs

    def invalid(self, py, rs, args, reason):
        left, right = call(py, TOOL, args), call(rs, TOOL, args)
        for result in (left, right):
            self.assertTrue(result["isError"], result)
            self.assertNotIn("structuredContent", result)
            self.assertEqual(len(result["content"]), 1)
            self.assertIn(reason, result["content"][0]["text"])
        self.assertNotIn(SECRET, right["content"][0]["text"])

    def test_ready_missing_conflict_and_unsafe_in_all_roles(self):
        with fixture() as (base, state, py_env, rs_env, register, snapshot):
            cases = {}
            def case(name, beads_location, beads_status, specs_location, specs_status, readable):
                root, wid = register(name)
                cases[name] = (wid, (beads_location, beads_status, specs_location, specs_status, readable))
                return root, wid
            case("missing", "external", "missing", "external", "missing", False)
            root, _ = case("local-ready", "workspace", "ready", "workspace", "ready", True)
            local_beads(root)
            local_specs(root)
            root, _ = case("local-partial", "workspace", "incomplete", "workspace", "incomplete", True)
            mkdir(root / ".beads")
            mkdir(root / "openspec" / "changes")
            _, wid = case("external-ready", "external", "ready", "external", "ready", True)
            external_beads(state, wid)
            external_specs(state, wid)
            root, wid = case("duplicate", "workspace", "conflict", "unknown", "conflict", False)
            local_beads(root)
            local_specs(root)
            external_beads(state, wid)
            external_specs(state, wid)
            _, wid = case("bound-missing", "external", "missing", "unknown", "incomplete", False)
            with closing(sqlite3.connect(state / "state.sqlite3")) as conn:
                conn.execute("INSERT INTO workspace_bindings(workspace_id,private_specs) VALUES (?,1)", (wid,))
                conn.commit()
            _, wid = case("external-unbound", "external", "missing", "unknown", "incomplete", False)
            external_specs(state, wid, bound=False)
            _, wid = case("external-incomplete", "external", "missing", "unknown", "incomplete", False)
            external_specs(state, wid, complete=False)
            root, _ = case("unsafe-local", "workspace", "unsafe", "unknown", "unsafe", False)
            decoy = mkdir(base / "never-follow")
            local_beads(decoy)
            local_specs(decoy)
            (root / ".beads").symlink_to(decoy / ".beads")
            (root / "openspec").symlink_to(decoy / "openspec")
            root, wid = case("unsafe-competing", "workspace", "unsafe", "unknown", "unsafe", False)
            local_beads(root)
            local_specs(root)
            (state / "beads" / wid).symlink_to(decoy / ".beads")
            (state / "specs" / wid).symlink_to(decoy / "openspec")
            root, _ = case("unsafe-entries", "workspace", "unsafe", "workspace", "unsafe", False)
            local_beads(root)
            spec = local_specs(root)
            (spec / "changes").rmdir()
            (spec / "changes").symlink_to(decoy / "openspec" / "changes")
            (root / ".beads.gate.lock").hardlink_to(decoy / ".beads" / "config.yaml")
            root, _ = case("permission-denied-probes", "workspace", "permission_denied",
                           "workspace", "permission_denied", True)
            readonly_permissions = (local_beads(root) / "embeddeddolt", local_specs(root) / "changes")
            for path in readonly_permissions:
                path.chmod(0o500)
            root, _ = case("permission-denied-home", "workspace", "permission_denied",
                           "workspace", "permission_denied", False)
            inaccessible = (local_beads(root), local_specs(root))
            for path in inaccessible:
                path.chmod(0o000)
            root, wid = case("invalid-private-mode", "external", "missing", "unknown", "unsafe", False)
            unsafe_mode = external_specs(state, wid)
            unsafe_mode.chmod(0o755)
            snapshot()
            try:
                before = path_footprint(base)
                registry = state / "state.sqlite3"
                bytes_before = [(p, p.read_bytes()) for p in (registry, state / SNAPSHOT)]
                for role, flags in PROFILES.items():
                    with self.subTest(role=role), self.paired(py_env, rs_env, flags) as (py, rs):
                        self.assertEqual(py.list_tools()[TOOL], rs.list_tools()[TOOL])
                        for name, (wid, expected) in cases.items():
                            with self.subTest(case=name):
                                bead, spec = self.pair(py, rs, wid, expected, ignored_extra=SECRET)
                                if name == "local-partial":
                                    self.assertEqual(bead["checks"], {"config": "missing", "dolt": "missing",
                                                                     "workspace_gate": "ready", "dolt_gate": "ready"})
                                    self.assertEqual(spec["checks"], {"changes": "ready", "specs": "missing"})
                                if name == "unsafe-entries":
                                    self.assertEqual(bead["checks"]["workspace_gate"], "unsafe")
                                    self.assertEqual(spec["checks"]["changes"], "unsafe")
                        for args, reason in (({"ignored_input": SECRET}, "Field required"),
                                             ({"workspace_id": [SECRET]}, "Input should be a valid string"),
                                             ({"workspace_id": None}, "Input should be a valid string"),
                                             ({"workspace_id": ""}, GENERIC), ({"workspace_id": "missing"}, GENERIC)):
                            self.invalid(py, rs, args, reason)
                self.assertEqual(path_footprint(base), before)
                self.assertEqual([(p, p.read_bytes()) for p, _ in bytes_before], bytes_before)
            finally:
                for path in (*readonly_permissions, *inaccessible, unsafe_mode):
                    path.chmod(0o700)

    def test_actual_kernel_readonly_mounts_in_all_roles(self):
        with fixture() as (base, state, py_env, rs_env, register, snapshot):
            root, wid = register("read-only-mounts")
            local_beads(root)
            local_specs(root)
            snapshot()
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), self.paired(
                    py_env, rs_env, flags, lambda command: read_only_command(command, base, root),
                ) as (py, rs):
                    bead, spec = self.pair(py, rs, wid, ("workspace", "read_only", "workspace", "read_only", True))
                    self.assertEqual(bead["checks"], {"config": "ready", "dolt": "read_only",
                                                      "workspace_gate": "ready", "dolt_gate": "read_only"})
                    self.assertEqual(spec["checks"], {"changes": "read_only", "specs": "read_only"})
            self.assertEqual(path_footprint(base), before)

    def test_fail_closed_registry_and_workspace_boundary(self):
        with fixture() as (base, state, py_env, rs_env, register, snapshot):
            outsider, wid = register("owned-outside", outside=True)
            local_beads(outsider)
            local_specs(outsider)
            local, did = register("unlink-before-read")
            local.rmdir()
            local.symlink_to(outsider)
            snapshot()
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), self.paired(py_env, rs_env, flags) as (py, rs):
                    accepted = call(py, TOOL, {"workspace_id": wid})
                    self.assertFalse(accepted["isError"], accepted)
                    for rejected_id in (wid, did, str(outsider)):
                        refused = call(rs, TOOL, {"workspace_id": rejected_id})
                        self.assertTrue(refused["isError"])
                        self.assertEqual(refused["content"][0]["text"], GENERIC)
            self.assertEqual(path_footprint(base), before)

            not_a_registry = mkdir(base / "missing-registry")
            env = rs_env | {"MCP_LAB_SPIKE_DIR": str(not_a_registry)}
            with server("rust", env, [RUST], stderr=subprocess.DEVNULL) as (rs, _):
                self.assertIn(TOOL, rs.list_tools())
                self.assertTrue(call(rs, TOOL, {"workspace_id": wid})["isError"])
            self.assertEqual(list(not_a_registry.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
