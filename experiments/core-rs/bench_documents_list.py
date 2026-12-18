"""Interleave warm documents_list calls on synthetic Linux collections."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import random
import tempfile
from time import perf_counter_ns

from bench_registry_cli import summarize
from catalog_parity import stdio


def list_documents(session):
    start = perf_counter_ns()
    result = session.request("tools/call", {
        "name": "documents_list", "arguments": {"collection_id": "fixture"},
    })
    return (perf_counter_ns() - start) / 1e6, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--rounds", default=150, type=int)
    args = parser.parse_args()
    if args.rounds < 2:
        parser.error("--rounds requires at least two pairs")
    binaries = [args.baseline.resolve(strict=True), args.candidate.resolve(strict=True)]
    rng = random.Random(281)
    for count, skipped in ((10, 0), (180, 0), (180, 4500)):
        with tempfile.TemporaryDirectory(prefix="mcp-docs-perf-", dir="/dev/shm") as tmp, ExitStack() as stack:
            root = Path(tmp)
            ordinary = [f"Résumé-{i:04d}.cſv" for i in range(count)]
            for name in ordinary:
                (root / name).write_bytes(b"fixture")
            for i in range(skipped):
                (root / f"Résumé-{i:04d}.bin").touch()
            (root / "paſsword.txt").write_bytes(b"synthetic blocked")
            (root / "alias.txt").symlink_to(root / ordinary[0])
            os.link(root / ordinary[-1], root / "hardlink.txt")
            env = {"HOME": tmp, "MCP_LAB_SPIKE_DIR": tmp, "PATH": os.defpath,
                   "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({"fixture": tmp})}
            def fingerprint():
                return sorted((entry.name, entry.lstat().st_ino, entry.lstat().st_mtime_ns)
                              for entry in root.iterdir())
            before = fingerprint()
            sessions = []
            for executable in binaries:
                session, _ = stack.enter_context(stdio([executable], env, 45, cwd=tmp))
                session.initialize("documents-list-bench")
                session.send("notifications/initialized", {})
                sessions.append(session)
            _, expected = list_documents(sessions[0])
            if expected.get("isError") or [row["name"] for row in expected["structuredContent"]["entries"]] != ordinary[:-1]:
                raise RuntimeError(f"baseline listing did not match the synthetic fixture: {expected.get('isError')}")
            samples = [[], []]
            for i in range(args.rounds + 10):
                for which in rng.sample((0, 1), 2):
                    elapsed, out = list_documents(sessions[which])
                    if out != expected:
                        raise RuntimeError("listing output changed")
                    if i >= 10:
                        samples[which].append(elapsed)
            if fingerprint() != before:
                raise RuntimeError("listing modified fixture entries")
            print(json.dumps({"visible_entries": count - 1, "ignored_suffixes": skipped,
                              "pairs": args.rounds, "baseline": summarize(samples[0]),
                              "candidate": summarize(samples[1])}))


if __name__ == "__main__":
    main()
