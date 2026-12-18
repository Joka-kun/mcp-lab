"""Interleave baseline and candidate workflow list on disposable registries."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import subprocess
from time import perf_counter_ns

from bench_registry_cli import summarize
from check_registry_cli import fingerprint, registry


def populate(db, history, repeats):
    with closing(sqlite3.connect(db)) as conn:
        conn.executemany(
            "INSERT INTO workflow_runs(id,status,payload) VALUES(?, 'verified', '{}')",
            ((f"fixture-{i:08d}",) for i in range(history)),
        )
        conn.execute(
            "INSERT INTO workflow_events(run_id,status) SELECT id, 'verified' FROM workflow_runs ORDER BY rowid"
        )
        conn.executemany(
            "INSERT INTO workflow_events(run_id,status) VALUES (?, 'verified')",
            [(f"fixture-{history - 1:08d}",)] * repeats,
        )
        conn.commit()


def run(binary, env):
    start = perf_counter_ns()
    proc = subprocess.run(
        [binary, "workflow", "list", "--limit", "100"], env=env, cwd=env["HOME"],
        capture_output=True, check=True, timeout=10,
    )
    return (perf_counter_ns() - start) / 1e6, (proc.stdout, proc.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--rounds", default=150, type=int)
    args = parser.parse_args()
    if args.rounds < 2:
        parser.error("--rounds requires at least two pairs")
    binaries = [args.baseline.resolve(strict=True), args.candidate.resolve(strict=True)]
    randomizer = random.Random(281)
    for count, repeats in ((100, 0), (100, 24_000), (10_000, 0),
                           (10_000, 1_600), (10_000, 24_000), (10_000, 120_000)):
        with registry(False) as (env, db):
            populate(db, count, repeats)
            before = fingerprint(db)
            _, expected = run(binaries[0], env)
            ids = [row["id"] for row in json.loads(expected[0])]
            if expected[1] or ids != [f"fixture-{i:08d}" for i in range(count - 1, count - 101, -1)]:
                raise RuntimeError("baseline output did not match the fixture")
            samples = [[], []]
            for i in range(args.rounds + 10):
                for which in randomizer.sample((0, 1), 2):
                    elapsed, out = run(binaries[which], env)
                    if out != expected:
                        raise RuntimeError("CLI output changed")
                    if i >= 10:
                        samples[which].append(elapsed)
            if fingerprint(db) != before:
                raise RuntimeError("CLI modified the registry")
            print(json.dumps({"history": count, "tail_repeats": repeats, "pairs": args.rounds,
                              "baseline": summarize(samples[0]), "candidate": summarize(samples[1])}))


if __name__ == "__main__":
    main()
