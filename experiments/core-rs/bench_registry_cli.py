"""Interleave baseline and candidate release builds on isolated CLI registries.

Run with the project's Python environment. Both binaries must support the
same registry schema. Fixture setup and output comparison are not timed.
"""

import argparse
import json
from pathlib import Path
import random
import statistics
import subprocess
from time import perf_counter_ns

from check_registry_cli import fingerprint, populate_projects, populate_workspaces, registry


def run(binary, env, inventory):
    start = perf_counter_ns()
    proc = subprocess.run(
        [binary, inventory, "list"], env=env, cwd=env["HOME"],
        capture_output=True, check=True, timeout=10,
    )
    return (perf_counter_ns() - start) / 1e6, (proc.stdout, proc.stderr)


def summarize(ms):
    def percentile(p):
        return statistics.quantiles(ms, n=100, method="inclusive")[p - 1]
    return {"p50_ms": round(statistics.median(ms), 3),
            "p95_ms": round(percentile(95), 3), "p99_ms": round(percentile(99), 3)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--inventory", choices=("workspace", "project"), default="workspace")
    parser.add_argument("--rounds", default=150, type=int)
    args = parser.parse_args()
    if args.rounds < 2:
        parser.error("--rounds requires at least two pairs")
    binaries = [args.baseline.resolve(strict=True), args.candidate.resolve(strict=True)]
    randomizer = random.Random(281)
    for count in (3, 100, 1000):
        with registry(False) as (env, db):
            populate = populate_workspaces if args.inventory == "workspace" else populate_projects
            populate(db, count)
            before = fingerprint(db)
            _, expected = run(binaries[0], env, args.inventory)
            if expected[1] or len(json.loads(expected[0])) != count:
                raise RuntimeError("baseline output did not match the fixture")
            samples = [[], []]
            for i in range(args.rounds + 10):
                for which in randomizer.sample((0, 1), 2):
                    elapsed, out = run(binaries[which], env, args.inventory)
                    if out != expected:
                        raise RuntimeError("CLI output changed")
                    if i >= 10:
                        samples[which].append(elapsed)
            if fingerprint(db) != before:
                raise RuntimeError("CLI modified the registry")
            print(json.dumps({"inventory": args.inventory, "rows": count, "bytes": len(expected[0]), "pairs": args.rounds,
                              "baseline": summarize(samples[0]), "candidate": summarize(samples[1])}))


if __name__ == "__main__":
    main()
