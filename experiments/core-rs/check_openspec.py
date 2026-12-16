"""Compare the allowlisted OpenSpec reads against real MCP Core on disposable stores."""

import hashlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from catalog_parity import PROFILES
from check import CORE, SNAPSHOT, call_params, inventory, server, successful_read
from mcp_lab.state import register_workspace

NAME = "openspec_read_artifact"
CHANGE = "workspace-contract"
CAPABILITY = "registry-view"
ERROR = {"isError": True, "content": [{"type": "text", "text": f"Error executing tool {NAME}"}]}
TARGETS = {
    "proposal": "proposal.md", "design": "design.md", "tasks": "tasks.md",
    "spec_delta": f"specs/{CAPABILITY}/spec.md",
}
MAX_BYTES = 256 * 1024


def make_change(root, key):
    openspec = root / "openspec"
    change = openspec / "changes" / CHANGE
    (openspec / "specs").mkdir(parents=True)
    (change / "specs" / CAPABILITY).mkdir(parents=True)
    (change / ".openspec.yaml").write_text("schema: spec-driven\n", encoding="utf-8")
    for artifact, path in TARGETS.items():
        (change / path).write_bytes(f"# {key}: {artifact}\r\n\nТекст 🌿\n".encode())
    return change


@contextmanager
def artifact_fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-openspec-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source, copy = base / "registry", base / "fixture"
        copy.mkdir(mode=0o700)
        names = ("local", "private", "uninitialized", "conflict", "unbound", "missing-bound", "outside", "blank-id")
        roots = {name: copy / "registered" / name for name in names}
        roots["outside"] = base / "outside"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(source)}):
            ids = {}
            for name, root in roots.items():
                root.mkdir(parents=True)
                ids[name] = register_workspace(name, root).id
        changes = {name: make_change(roots[name], name) for name in ("local", "conflict", "outside", "blank-id")}
        private = copy / "specs"
        private.mkdir(mode=0o700)
        for name in ("private", "conflict", "unbound"):
            path = private / ids[name]
            path.mkdir(mode=0o700)
            (path / ".git").mkdir()
            change = make_change(path, name)
            if name == "private":
                changes[name] = change
        shutil.copytree(private, source / "specs")
        with closing(sqlite3.connect(source / "state.sqlite3")) as db:
            db.executemany("INSERT INTO workspace_bindings(workspace_id, private_specs) VALUES (?, 1)",
                           [(ids[name],) for name in ("private", "conflict", "missing-bound")])
            # A damaged snapshot can contain a row the registry API would never create.
            blank_id = " \x1c\t"
            db.execute("UPDATE workspaces SET id = ? WHERE id = ?", (blank_id, ids["blank-id"]))
            ids["blank-id"] = blank_id
            db.commit()
        shutil.copy(source / "state.sqlite3", copy / SNAPSHOT)
        env = {"HOME": str(base), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(source),
               "MCP_LAB_SPIKE_DIR": str(copy)}
        rust_env = {**env, "MCP_LAB_STATE_DIR": str(base / "must-stay-missing")}
        yield env, rust_env, ids, changes


def artifact_args(workspace_id, name="proposal", **kwargs):
    return {"workspace_id": workspace_id, "change": CHANGE, "artifact": name, **kwargs}


def failed(session, args):
    return session.request("tools/call", call_params(NAME, args))


class ArtifactContract(unittest.TestCase):
    def test_artifacts_match_real_core_in_all_profiles(self):
        with artifact_fixture() as (env, rust_env, ids, changes):
            before = inventory(env)
            cases = []
            for location in ("local", "private"):
                for artifact, path in TARGETS.items():
                    args = artifact_args(ids[location], artifact)
                    if artifact == "spec_delta":
                        args["capability"] = CAPABILITY
                    elif artifact == "design":
                        args["capability"] = None
                    cases.append((location, path, args))
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    with server("core", env, [*CORE, *flags]) as (session, _):
                        expected = [successful_read(session, NAME, args) for _, _, args in cases]
                    with server("rust", rust_env) as (session, _):
                        for (location, path, args), result in zip(cases, expected):
                            with self.subTest(location=location, artifact=args["artifact"]):
                                data = (changes[location] / path).read_bytes()
                                self.assertEqual(result["structuredContent"], {
                                    **args, "capability": args.get("capability"),
                                    "path": f"openspec/changes/{CHANGE}/{path}", "content": data.decode("utf-8"),
                                    "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data),
                                })
                                self.assertEqual(successful_read(session, NAME, args), result)
            self.assertEqual(inventory(env), before)
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())

    def test_scope_and_storage_refusals(self):
        with artifact_fixture() as (env, rust_env, ids, _):
            before = inventory(env)
            local = artifact_args(ids["local"])
            bad = [artifact_args(ids[name])
                   for name in ("uninitialized", "conflict", "unbound", "missing-bound", "blank-id")]
            bad += [artifact_args("not-registered"), {**local, "change": "../outside"},
                    {**local, "artifact": "unlisted"}, {**local, "capability": CAPABILITY},
                    {**local, "artifact": "spec_delta"}, {**local, "artifact": "spec_delta", "capability": "../outside"}]
            outside = artifact_args(ids["outside"])
            with server("core", env, stderr=subprocess.DEVNULL) as (session, _):
                self.assertEqual([failed(session, args) for args in bad], [ERROR] * len(bad))
                successful_read(session, NAME, outside)  # Only the operator's fixture may be accessed by Rust.
                answer = successful_read(session, NAME, local)
                self.assertEqual(successful_read(session, NAME, {**local, "path": "outside"}), answer)
            with server("rust", rust_env) as (session, _):
                self.assertEqual([failed(session, args) for args in [*bad, outside]], [ERROR] * (len(bad) + 1))
                for args in ({}, {**local, "artifact": False}, {**local, "capability": 42}):
                    result = failed(session, args)
                    self.assertTrue(result["isError"])
                    self.assertNotIn("structuredContent", result)
                extra = session.rpc("tools/call", call_params(NAME, {**local, "path": "outside"}))
                self.assertEqual(extra["error"]["code"], -32602)
                for tool in ("openspec_list", "openspec_show", "openspec_write_artifact"):
                    denied = session.rpc("tools/call", call_params(tool, local))
                    self.assertEqual(denied["error"]["code"], -32602)
                self.assertEqual(successful_read(session, NAME, local), answer)
            self.assertEqual(inventory(env), before)
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())

    def test_bounded_file_and_metadata_checks(self):
        for case in ("symlink", "hardlink", "fifo", "oversize", "invalid-utf8", "binary", "absent", "change-link",
                     "marker-absent", "marker-invalid-utf8"):
            with self.subTest(case=case), artifact_fixture() as (env, rust_env, ids, changes):
                change = changes["local"]
                target, marker = change / TARGETS["proposal"], change / ".openspec.yaml"
                outside = Path(env["HOME"]) / "retained"
                if case == "symlink":
                    target.rename(outside)
                    target.symlink_to(outside)
                elif case == "hardlink":
                    outside.hardlink_to(target)
                elif case == "fifo":
                    target.unlink()
                    os.mkfifo(target)
                elif case == "oversize":
                    target.write_bytes(b"a" * (MAX_BYTES + 1))
                elif case == "invalid-utf8":
                    target.write_bytes(b"\xff")
                elif case == "binary":
                    target.write_bytes(b"x\x00y")
                elif case == "absent":
                    target.unlink()
                elif case == "change-link":
                    change.rename(outside)
                    change.symlink_to(outside, target_is_directory=True)
                elif case == "marker-absent":
                    marker.unlink()
                else:
                    marker.write_bytes(b"\xff")
                before = inventory(env)
                args = artifact_args(ids["local"])
                with server("core", env, stderr=subprocess.DEVNULL) as (session, _):
                    self.assertEqual(failed(session, args), ERROR)
                with server("rust", rust_env) as (session, _):
                    self.assertEqual(failed(session, args), ERROR)
                self.assertEqual(inventory(env), before)

    def test_exact_byte_limit_and_reread(self):
        with artifact_fixture() as (env, rust_env, ids, changes):
            target = changes["local"] / TARGETS["proposal"]
            target.write_bytes(b"a" * MAX_BYTES)
            args = artifact_args(ids["local"])
            with server("core", env) as (session, _):
                expected = successful_read(session, NAME, args)
            self.assertEqual(expected["structuredContent"]["size_bytes"], MAX_BYTES)
            with server("rust", rust_env) as (session, _):
                self.assertEqual(successful_read(session, NAME, args), expected)
                target.write_bytes(b"b" * MAX_BYTES)
                before = inventory(env)
                result = successful_read(session, NAME, args)
                self.assertEqual(result["structuredContent"]["sha256"], hashlib.sha256(b"b" * MAX_BYTES).hexdigest())
                self.assertNotEqual(result, expected)
                self.assertEqual(inventory(env), before)


if __name__ == "__main__":
    unittest.main()
