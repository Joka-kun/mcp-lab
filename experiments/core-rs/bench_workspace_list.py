"""Measure the actual workspace_list MCP call on disposable SQLite snapshots.

Run with MCP Lab's locked Python environment and a release Rust Core binary
built from the same checkout. Fixture setup and validation are not timed.
"""

import shutil
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from check import SNAPSHOT, benchmark, fixture
from check_registry_cli import populate_workspaces


@contextmanager
def workspace_fixture(count):
    with fixture(populated=False) as env:
        database = Path(env["MCP_LAB_STATE_DIR"]) / "state.sqlite3"
        populate_workspaces(database, count)
        shutil.copyfile(database, Path(env["MCP_LAB_SPIKE_DIR"]) / SNAPSHOT)
        yield env


if __name__ == "__main__":
    # 1000 is the Rust snapshot reader's current supported row ceiling.
    for count in (3, 100, 1000):
        benchmark(
            rounds=12, warm=16, name="workspace_list", expected_rows=count,
            variants=("core", "rust"), make_fixture=partial(workspace_fixture, count),
        )
