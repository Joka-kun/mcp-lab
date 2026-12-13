"""Read-only planner for UID-mapped access to registered local Beads stores."""
from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path
from uuid import UUID


def canonical(path: Path) -> Path:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError(f"noncanonical or symbolic path: {path}")
    return path


def check(path: Path, directory: bool, uid: int, gid: int) -> None:
    info = path.lstat()
    correct = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not correct or (info.st_uid, info.st_gid) != (uid, gid):
        raise ValueError(f"unexpected type or owner: {path}")
    if info.st_mode & 0o022 or (not directory and info.st_nlink != 1):
        raise ValueError(f"unsafe mode or link count: {path}")


def plan_access(rows: list[dict], catalog: Path, access: Path, *,
                uid: int, gid: int, mapped_uid: int = 65532,
                mapped_gid: int = 65532) -> dict:
    catalog = canonical(catalog)
    if not catalog.is_dir():
        raise ValueError("catalog must be a directory")
    if (not access.is_absolute() or access.resolve() != access
            or access == Path("/") or access.is_relative_to(catalog)
            or catalog.is_relative_to(access)):
        raise ValueError("access root must be canonical and outside the project catalog")
    if any(type(n) is not int or n <= 0 for n in (uid, gid, mapped_uid, mapped_gid)):
        raise ValueError("non-root numeric identities required")
    seen_ids, seen_paths = set(), set()
    mounts, volumes, skipped = [], [], []
    for row in sorted(rows, key=lambda row: row["id"]):
        key = row["id"]
        if not isinstance(key, str) or str(UUID(key)) != key:
            raise ValueError("canonical workspace UUID required")
        root = Path(row["path"])
        if key in seen_ids or root in seen_paths:
            raise ValueError("duplicate registered workspace")
        seen_ids.add(key)
        seen_paths.add(root)
        if not root.is_absolute() or ".." in root.parts:
            raise ValueError(f"invalid registered path: {root}")
        if root == catalog or not root.is_relative_to(catalog):
            skipped.append({"workspace_id": key, "reason": "outside_catalog"})
            continue
        canonical(root)
        if not root.is_dir():
            raise ValueError(f"registered workspace is not a directory: {root}")
        store = root / ".beads"
        if not store.exists() and not store.is_symlink():
            skipped.append({"workspace_id": key, "reason": "no_local_store"})
            continue
        db = store / "embeddeddolt"
        db_gate = store / "embeddeddolt.gate.lock"
        gate = root / ".beads.gate.lock"
        for path, is_dir in ((store, True), (db, True), (store / "config.yaml", False),
                             (db_gate, False), (gate, False)):
            check(path, is_dir, uid, gid)
        mapped = access / "workspaces" / key
        for source, target in ((store, mapped / "store"), (gate, mapped / "gate")):
            mounts.append({"workspace_id": key, "source": str(source),
                           "target": str(target), "uid_map": f"{uid}:{mapped_uid}:1",
                           "gid_map": f"{gid}:{mapped_gid}:1"})
        for source, target, read_only in (
            (mapped / "store", store, True),
            (mapped / "store" / "embeddeddolt", db, False),
            (mapped / "store" / "embeddeddolt.gate.lock", db_gate, False),
            (mapped / "gate", gate, False),
        ):
            volumes.append({"type": "bind", "source": str(source), "target": str(target),
                            "read_only": read_only, "bind": {"create_host_path": False}})
    return {"host_mounts": mounts, "skipped": skipped,
            "compose": {"services": {"mcp": {"volumes": volumes}}}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True,
                        help="trusted operator snapshot of workspace_list")
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--access-root", type=Path, required=True)
    parser.add_argument("--owner-uid", type=int, default=os.getuid())
    parser.add_argument("--owner-gid", type=int, default=os.getgid())
    parser.add_argument("--format", choices=("plan", "compose"), default="plan")
    args = parser.parse_args()
    registry = json.loads(args.registry.read_text(encoding="utf-8"))
    rows = registry["result"] if isinstance(registry, dict) else registry
    result = plan_access(rows, args.catalog, args.access_root,
                         uid=args.owner_uid, gid=args.owner_gid)
    print(json.dumps(result if args.format == "plan" else result["compose"], indent=2))


if __name__ == "__main__":
    main()
