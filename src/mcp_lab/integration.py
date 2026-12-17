"""Internal preparation of compatible, independently approved workflow trees."""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from typing import Any

from mcp_lab.git import run_git as _git
from mcp_lab.orchestrator import (
    _MAX_PATCH,
    _locked_run,
    _snapshot,
    _workflow_scratch,
    _write,
)
from mcp_lab.state import resolve_workspace


def prepare_integration(run_ids: list[str]) -> dict[str, Any]:
    """Build an unpersisted combined candidate from approved runs.

    Runs are locked in a deterministic order, while the result retains the
    caller's selection order. Each verified patch is independently rebuilt
    from its recorded base before any patches are combined.
    """
    if (
        not isinstance(run_ids, list)
        or not 2 <= len(run_ids) <= 8
        or any(not isinstance(run_id, str) for run_id in run_ids)
        or len(set(run_ids)) != len(run_ids)
    ):
        raise ValueError("select between 2 and 8 distinct workflow runs")

    locked: dict[str, tuple[Path, dict[str, Any]]] = {}
    with ExitStack() as locks:
        for run_id in sorted(run_ids):
            locked[run_id] = locks.enter_context(_locked_run(run_id))

        runs = [locked[run_id] for run_id in run_ids]
        identities: list[tuple[str, str, str]] = []
        for _directory, run in runs:
            if run.get("status") != "verified" or not run.get("attempts"):
                raise ValueError("every selected workflow must have a verified latest attempt")
            latest = run["attempts"][-1]
            tree = latest.get("verified_tree")
            review = run.get("review") or {}
            if (
                not isinstance(tree, str)
                or review.get("decision") != "approved"
                or review.get("verified_tree") != tree
            ):
                raise ValueError("every selected workflow must be approved for its latest verified tree")
            workspace_id = run.get("workspace_id")
            base_commit = run.get("base_commit")
            if not isinstance(workspace_id, str) or not isinstance(base_commit, str):
                raise ValueError("selected workflow is missing its workspace or base commit")
            identities.append((workspace_id, base_commit, tree))

        workspace_id, base_commit, _ = identities[0]
        if any(item[0] != workspace_id for item in identities):
            raise ValueError("selected workflows belong to different workspaces")
        if any(item[1] != base_commit for item in identities):
            raise ValueError("selected workflows use different base commits")

        _, root = resolve_workspace(workspace_id)
        if any(run.get("workspace_path") != str(root) for _, run in runs):
            raise ValueError("registered workspace path changed after a workflow started")

        # Keep the first disposable staging tree alive as the merge target.
        first_directory, first_run = runs[0]
        with _workflow_scratch(first_directory) as first_stage:
            first_checkout, first_home, _, first_tree = _snapshot(first_directory, first_stage, first_run)
            if _git(root, first_home, "rev-parse", "HEAD") != base_commit:
                raise ValueError("the selected workflow base is no longer the current workspace HEAD")
            seen_trees = {first_tree}
            for (directory, run), (_, _, expected_tree) in zip(runs[1:], identities[1:]):
                with _workflow_scratch(directory) as stage:
                    _checkout, _home, _, tree = _snapshot(directory, stage, run)
                    if tree != expected_tree:
                        raise ValueError("the selected workflow's latest tree changed")
                    if tree in seen_trees:
                        continue
                    seen_trees.add(tree)
                    # Regenerate with full blob IDs for three-way merges even
                    # when the original agent supplied a minimal unified diff.
                    patch_bytes = _git(
                        _checkout, _home, "diff", "--cached", "--no-ext-diff",
                        "--no-textconv", "--full-index", "--binary", "--",
                        exact_text=True, max_output_bytes=_MAX_PATCH,
                    ).encode("utf-8")
                    merge_patch = first_stage / f"integration-{len(seen_trees)}.patch"
                    _write(merge_patch, patch_bytes)
                    _git(
                        first_checkout, first_home, "apply", "--3way", "--index", "--", str(merge_patch)
                    )

            combined_tree = _git(first_checkout, first_home, "write-tree")
            patch = _git(
                first_checkout, first_home, "diff", "--cached", "--no-color",
                "--no-ext-diff", "--no-textconv", "--unified=3", "--full-index", "--",
                exact_text=True, max_output_bytes=_MAX_PATCH,
            )
            if not patch.startswith("diff --git "):
                raise ValueError("the selection has no combined patch")
            # Verify the exact bytes a different chat will submit, without
            # touching the caller's index or relying on a successful merge alone.
            replay = first_stage / "combined.patch"
            _write(replay, patch.encode("utf-8"))
            env = {"GIT_INDEX_FILE": str(first_stage / "replay-index")}
            _git(first_checkout, first_home, "read-tree", base_commit, environment=env)
            _git(first_checkout, first_home, "apply", "--cached", "--", str(replay), environment=env)
            if _git(first_checkout, first_home, "write-tree", environment=env) != combined_tree:
                raise ValueError("combined patch did not reproduce the proposed tree")
            if _git(root, first_home, "rev-parse", "HEAD") != base_commit:
                raise ValueError("workspace HEAD moved during integration")
            return {
                "run_ids": list(run_ids),
                "base_commit": base_commit,
                "workspace_id": workspace_id,
                "tree": combined_tree,
                "patch": patch,
                "verified": False,
            }
