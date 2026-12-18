"""Measure cold MCP initialize and tools/list with fixed disposable environments."""

import argparse
import json
from pathlib import Path
import random
from time import perf_counter_ns

from bench_registry_cli import summarize
from catalog_parity import stdio
from check_registry_cli import fingerprint, registry


def sample(binary, env, flags):
    with stdio([binary, "server", "run", *flags], env, 5, cwd=env["HOME"]) as (session, started):
        caps = session.initialize("catalog-startup")
        elapsed_init = (perf_counter_ns() - started) / 1e6
        session.send("notifications/initialized", {})
        tools = tuple(session.list_tools().items())
        elapsed_list = (perf_counter_ns() - started) / 1e6
        return (elapsed_init, elapsed_list), (caps, tools)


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
    with registry(False) as (registry_env, db):
        before = fingerprint(db)
        fixture_env = {k: v for k, v in registry_env.items() if k != "MCP_LAB_STATE_DIR"}
        fixture_env["MCP_LAB_SPIKE_DIR"] = fixture_env["HOME"]
        cases = (
            ("observer", registry_env | {"MCP_LAB_BROKER_SOCKET": str(db.parent.parent / "broker.sock")},
             ("--live-read-only",), 3),
            ("owner", fixture_env | {"MCP_LAB_SPIKE_BEADS": "owner", "MCP_LAB_SPIKE_WRITABLE": "1"},
             (), 11),
            ("full", fixture_env, (), 89),
        )
        for mode, env, flags, count in cases:
            _, expected = sample(binaries[0], env, flags)
            if len(expected[1]) != count:
                raise RuntimeError(f"baseline advertises an unexpected number of tools for {mode}")
            results = [[[], []], [[], []]]
            for i in range(args.rounds + 10):
                for which in rng.sample((0, 1), 2):
                    elapsed, out = sample(binaries[which], env, flags)
                    if out != expected:
                        raise RuntimeError(f"MCP capabilities or ordered descriptors changed for {mode}")
                    if i >= 10:
                        for phase, ms in zip(results[which], elapsed):
                            phase.append(ms)
            print(json.dumps({
                "mode": mode, "tools": count, "pairs": args.rounds,
                "initialize": {"baseline": summarize(results[0][0]), "candidate": summarize(results[1][0])},
                "initialize_and_list": {"baseline": summarize(results[0][1]), "candidate": summarize(results[1][1])},
            }))
        if fingerprint(db) != before:
            raise RuntimeError("MCP startup or tools/list modified the registry")


if __name__ == "__main__":
    main()
