"""Compare migration receipt reads without running a migration or opening SQLite."""

import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from catalog_parity import PROFILES
from check import CORE, RUST, call_params, inventory, server, successful_read

NAME = "workspace_migration_status"
PRESENT, LEGACY_BOOL, LEGACY_FLOAT, STAGED, ABSENT, BAD_SCHEMA, BAD_JSON = (
    f"a0000000-0000-4000-8000-{index:012d}" for index in range(1, 8)
)


def error(detail=None):
    text = f"Error executing tool {NAME}"
    return {"isError": True, "content": [{"type": "text", "text": f"{text}: {detail}" if detail else text}]}


def receipt_dir(root, workspace_id):
    migrated = root / "migrated"
    migrated.mkdir(mode=0o700, exist_ok=True)
    workspace = migrated / workspace_id
    workspace.mkdir(mode=0o700, exist_ok=True)
    return workspace


def stage(root, workspace_id, data):
    path = receipt_dir(root, workspace_id) / "receipt.json"
    path.write_bytes(data)
    path.chmod(0o600)
    return path


@contextmanager
def receipt_fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-migration-status-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source, fixture = base / "registry", base / "fixture"
        source.mkdir(mode=0o700)
        fixture.mkdir(mode=0o700)
        env = {"HOME": str(base), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(source),
               "MCP_LAB_SPIKE_DIR": str(fixture)}
        rust_env = {**env, "MCP_LAB_STATE_DIR": str(base / "must-stay-missing")}
        yield env, rust_env, source, fixture


def failure(session, args):
    return session.request("tools/call", call_params(NAME, args))


class ReceiptContract(unittest.TestCase):
    def test_exact_status_and_order_in_every_profile_without_registry(self):
        with receipt_fixture() as (env, rust_env, source, fixture):
            pointer = Path(env["HOME"]) / "never-provision"
            payload = {
                "schema": 1, "workspace_id": PRESENT, "name": 'Реестр "Ё" 🌿', "path": str(pointer),
                "created_at": "20261216T010203Z", "preview_sha256": "d" * 64,
                "kinds": {
                    "beads": {"target": str(pointer / "beads"), "quarantine": str(pointer / ".beads.migrated"),
                              "digest": "a" * 64, "snapshot": "b" * 64},
                    "specs": {"target": str(pointer / "specs"), "quarantine": str(pointer / "openspec.migrated"),
                              "digest": "c" * 64, "snapshot": "d" * 64},
                },
                "binding": {"private_specs": False, "git_anchor": None}, "marker_added": True,
            }
            records = {
                PRESENT: payload, LEGACY_BOOL: {"schema": True}, LEGACY_FLOAT: {"schema": 1.0},
                STAGED: {"status": "not migrated", "workspace_id": STAGED},
                ABSENT: {"status": "not migrated", "workspace_id": ABSENT},
            }
            for location in (source, fixture):
                for key in (PRESENT, LEGACY_BOOL, LEGACY_FLOAT):
                    stage(location, key, json.dumps(records[key], indent=2).encode())
                receipt_dir(location, STAGED)  # A rollback may leave a parent without a receipt.
                stage(location, BAD_SCHEMA, b'{"schema": 2}')
            before = inventory(env)
            invalid_id = "a canonical registered workspace ID is required"
            rejected = {
                "not-an-id": error(invalid_id),
                PRESENT.upper(): error(invalid_id),
                BAD_SCHEMA: error("unsupported migration receipt schema"),
            }
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    with server("core", env, [*CORE, *flags], stderr=subprocess.DEVNULL) as (session, _):
                        actual = {key: successful_read(session, NAME, {"workspace_id": key}) for key in records}
                        self.assertEqual({key: failure(session, {"workspace_id": key}) for key in rejected}, rejected)
                    with server("rust", rust_env, [RUST, "server", "run", *flags]) as (session, _):
                        for key, payload in records.items():
                            result = successful_read(session, NAME, {"workspace_id": key})
                            self.assertEqual(result, actual[key])
                            # Object equality alone ignores field order and numeric representation.
                            self.assertEqual(result["content"], [
                                {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)},
                            ])
                            self.assertEqual(result["structuredContent"], payload)
                        self.assertEqual({key: failure(session, {"workspace_id": key}) for key in rejected}, rejected)
            self.assertEqual(inventory(env), before)
            for root in (source, fixture):
                self.assertEqual(list(root.glob("*.sqlite3*")), [])
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())
            self.assertFalse(pointer.exists())

    def test_absence_does_not_create_directories_or_allow_mutation(self):
        with receipt_fixture() as (env, rust_env, source, fixture):
            args = {"workspace_id": ABSENT}
            with server("core", env) as (session, _):
                expected = successful_read(session, NAME, args)
                self.assertEqual(successful_read(session, NAME, {**args, "path": "outside"}), expected)
            with server("rust", rust_env) as (session, _):
                self.assertEqual(successful_read(session, NAME, args), expected)
                for bad in ({}, {"workspace_id": None}, {"workspace_id": 42}):
                    self.assertEqual(failure(session, bad), {
                        "isError": True,
                        "content": [{"type": "text", "text": f"{NAME} requires a string workspace_id"}],
                    })
                # Unknown fields are ignored by the Python read-only tool;
                # neither runtime may interpret a caller-supplied path.
                self.assertEqual(successful_read(session, NAME, {**args, "path": "outside"}), expected)
                # Full-profile calls without writable fixture opt-in use the
                # explicit static tool refusal, not an argument-validation error.
                # Keep the no-side-effects assertion for each refused writer.
                before = inventory(env)
                for writer in ("workspace_store_migrate", "workspace_migration_rollback"):
                    response = session.rpc("tools/call", call_params(writer, {**args, "confirmed": True}))
                    self.assertNotIn("error", response)
                    self.assertEqual(response["result"], {
                        "isError": True,
                        "content": [{"type": "text", "text":
                                     f"Error executing tool {writer}: writable fixture was not explicitly selected"}],
                    })
                    self.assertEqual(inventory(env), before)
            self.assertEqual(list(fixture.iterdir()), [])
            self.assertFalse((source / "migrated").exists())
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())

    def test_receipt_is_bounded_and_never_follows_links(self):
        cases = ("outer-link", "workspace-link", "receipt-link", "dangling-link", "hardlink",
                 "public-dir", "public-file", "oversize", "fifo", "non-json", "invalid-utf8")
        for case in cases:
            with self.subTest(case=case), receipt_fixture() as (env, rust_env, _, fixture):
                # If an unsafe path were followed, this would be a successful receipt.
                valid = b'{"schema":1,"marker":"UNREADABLE_FIXTURE_TARGET"}'
                path = stage(fixture, BAD_JSON, valid)
                outside = Path(env["HOME"]) / "retained"
                if case == "outer-link":
                    outer = fixture / "migrated"
                    outer.rename(outside)
                    outer.symlink_to(outside, target_is_directory=True)
                elif case == "workspace-link":
                    path.parent.rename(outside)
                    path.parent.symlink_to(outside, target_is_directory=True)
                elif case == "receipt-link":
                    path.rename(outside)
                    path.symlink_to(outside)
                elif case == "dangling-link":
                    path.unlink()
                    path.symlink_to(outside)
                elif case == "hardlink":
                    outside.hardlink_to(path)
                elif case == "public-dir":
                    path.parent.chmod(0o755)
                elif case == "public-file":
                    path.chmod(0o644)
                elif case == "oversize":
                    path.write_bytes(valid + b" " * (128 * 1024))
                elif case == "fifo":
                    path.unlink()
                    os.mkfifo(path, mode=0o600)
                elif case == "non-json":
                    path.write_bytes(b"{UNREADABLE_FIXTURE_TARGET")
                else:
                    path.write_bytes(b"\xff")
                before = inventory(env)
                with server("rust", rust_env) as (session, _):
                    self.assertEqual(failure(session, {"workspace_id": BAD_JSON}), error())
                self.assertEqual(inventory(env), before)
                self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())


if __name__ == "__main__":
    unittest.main()
