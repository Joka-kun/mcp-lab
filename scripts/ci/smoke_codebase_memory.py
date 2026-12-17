from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters


def run(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int = 120,
) -> str:
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"command failed ({Path(command[0]).name}, exit {completed.returncode})\n"
            f"stdout:\n{completed.stdout[-4000:]}\n"
            f"stderr:\n{completed.stderr[-4000:]}"
        )
    return completed.stdout.strip()


def cli_tool(
    binary: Path,
    *,
    cwd: Path,
    env: dict[str, str],
    name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    raw = run(
        [
            str(binary),
            "--tool-profile=all",
            "cli",
            "--quiet",
            "--json",
            name,
            json.dumps(arguments, separators=(",", ":")),
        ],
        cwd=cwd,
        env=env,
        timeout=600,
    )
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{name} did not return a JSON MCP result: {raw[-3000:]}") from exc
    if not isinstance(result, dict):
        raise RuntimeError(f"{name} returned an unexpected result type: {type(result).__name__}")
    if result.get("isError"):
        raise RuntimeError(f"{name} returned an MCP error: {json.dumps(result)[:4000]}")
    return result


def result_text(result: dict[str, Any]) -> str:
    chunks = [
        item.get("text", "")
        for item in result.get("content", [])
        if isinstance(item, dict) and item.get("type") == "text"
    ]
    structured = result.get("structuredContent")
    if structured is not None:
        chunks.append(json.dumps(structured, ensure_ascii=False))
    return "\n".join(chunks)


def structured_payload(result: Any) -> dict[str, Any]:
    """Return one structured MCP tool payload from either client or CLI result."""
    if isinstance(result, dict):
        envelope = result
    elif hasattr(result, "model_dump"):
        envelope = result.model_dump(by_alias=True)
    else:
        envelope = {}

    structured = envelope.get("structuredContent")
    if isinstance(structured, dict):
        if isinstance(structured.get("result"), dict):
            structured = structured["result"]
        return structured

    blocks = envelope.get("content", []) or getattr(result, "content", [])
    chunks = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            chunks.append(block.get("text", ""))
        elif getattr(block, "type", None) == "text":
            chunks.append(getattr(block, "text", ""))
    raw = "\n".join(chunk for chunk in chunks if chunk)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"coverage tool did not return structured JSON: {raw[-3000:]}") from exc
    if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
        payload = payload["result"]
    if not isinstance(payload, dict):
        raise RuntimeError("coverage tool returned an unexpected structured result")
    return payload


def assert_exact_coverage_response(payload: dict[str, Any], requested_path: str) -> None:
    expected_count = 1
    metadata = payload.get("metadata")
    if (
        not isinstance(metadata, dict)
        or metadata.get("generation_matches") is not True
        or metadata.get("hash_records_complete") is not True
    ):
        raise RuntimeError(
            "coverage response did not confirm matching generation and complete hash records: "
            + json.dumps(payload, ensure_ascii=False)[:3000]
        )
    if (
        type(payload.get("path_total")) is not int
        or payload.get("path_total") != expected_count
        or type(payload.get("path_returned")) is not int
        or payload.get("path_returned") != expected_count
        or payload.get("path_has_more") is not False
    ):
        raise RuntimeError(
            "coverage response did not confirm exact, complete path totals: "
            + json.dumps(payload, ensure_ascii=False)[:3000]
        )
    rows = payload.get("paths")
    if not isinstance(rows, list) or len(rows) != expected_count:
        raise RuntimeError("coverage response did not return exactly one requested path row")
    row = rows[0]
    if (
        not isinstance(row, dict)
        or row.get("requested_path") != requested_path
        or row.get("path") != requested_path
        or row.get("status") != "no_recorded_issue"
        or row.get("freshness") != "metadata_match"
    ):
        raise RuntimeError(
            "coverage response did not exactly match the requested fresh source path: "
            + json.dumps(payload, ensure_ascii=False)[:3000]
        )


async def verify_scout_mcp(
    binary: Path, repo: Path, env: dict[str, str], expected_head_sha: str, project_id: str
) -> None:
    params = StdioServerParameters(
        command=str(binary),
        args=["--tool-profile=scout"],
        env=env,
        cwd=str(repo),
    )
    async with Client(params) as client:
        listing = await asyncio.wait_for(client.list_tools(), timeout=90)
        names = {tool.name for tool in listing.tools}

        required = {
            "search_graph",
            "trace_path",
            "get_code_snippet",
            "get_file_outline",
            "get_architecture",
            "list_projects",
            "index_status",
            "check_index_coverage",
        }
        forbidden = {
            "index_repository",
            "delete_project",
            "manage_adr",
            "ingest_traces",
        }
        missing = required - names
        exposed_mutations = forbidden & names
        if missing:
            raise RuntimeError(f"Codebase Memory scout profile is missing tools: {sorted(missing)}")
        if exposed_mutations:
            raise RuntimeError(
                f"Codebase Memory scout profile exposes maintenance tools: {sorted(exposed_mutations)}"
            )

        status = await asyncio.wait_for(
            client.call_tool(
                "index_status",
                {"project": project_id, "verbose": True, "format": "json"},
            ),
            timeout=90,
        )
        if status.is_error:
            raise RuntimeError("Codebase Memory MCP index_status failed after indexing")
        status_text = "\n".join(
            block.text for block in status.content if hasattr(block, "text")
        )
        if project_id not in status_text:
            raise RuntimeError(f"MCP index_status did not resolve the indexed project: {status_text[:2000]}")
        if str(repo) not in status_text or expected_head_sha not in status_text or "head_sha" not in status_text:
            raise RuntimeError(
                "MCP index_status Git context did not match the exact indexed checkout: "
                f"{status_text[:3000]}"
            )

        coverage = await asyncio.wait_for(
            client.call_tool(
                "check_index_coverage",
                {
                    "project": project_id,
                    "paths": ["src/mcp_lab/components.py"],
                    "format": "json",
                },
            ),
            timeout=90,
        )
        if coverage.is_error:
            raise RuntimeError("Codebase Memory MCP check_index_coverage failed")
        assert_exact_coverage_response(
            structured_payload(coverage),
            "src/mcp_lab/components.py",
        )

        search = await asyncio.wait_for(
            client.call_tool(
                "search_graph",
                {
                    "project": project_id,
                    "query": "component_summaries",
                    "limit": 5,
                    "format": "json",
                },
            ),
            timeout=90,
        )
        if search.is_error:
            raise RuntimeError("Codebase Memory MCP search_graph failed")
        search_text = "\n".join(
            block.text for block in search.content if hasattr(block, "text")
        )
        if "component_summaries" not in search_text:
            raise RuntimeError(
                f"MCP search_graph did not return the indexed symbol: {search_text[:3000]}"
            )

        trace = await asyncio.wait_for(
            client.call_tool(
                "trace_path",
                {
                    "project": project_id,
                    "function_name": "component_summaries",
                    "direction": "inbound",
                    "depth": 3,
                    "limit": 20,
                },
            ),
            timeout=90,
        )
        if trace.is_error:
            raise RuntimeError("Codebase Memory MCP trace_path failed")
        trace_text = "\n".join(
            block.text for block in trace.content if hasattr(block, "text")
        )
        if "component_summaries" not in trace_text:
            raise RuntimeError(
                f"MCP trace_path did not return the indexed symbol: {trace_text[:3000]}"
            )


def mcp_result_text(result) -> str:
    parts = [
        item.text for item in getattr(result, "content", [])
        if getattr(item, "text", None)
    ]
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        parts.append(json.dumps(structured, ensure_ascii=False))
    return "\n".join(parts)


async def verify_mcp_lab_gateway(
    repo: Path,
    env: dict[str, str],
    workspace_id: str,
    expected_head_sha: str,
) -> None:
    params = StdioServerParameters(
        command="mcp-lab",
        args=["--root", str(repo), "server", "run"],
        env=env,
        cwd=str(repo),
    )
    async with Client(params) as client:
        listing = await asyncio.wait_for(client.list_tools(), timeout=90)
        names = {tool.name for tool in listing.tools}
        required = {"workspace_list", "dev_workspace_context", "codebase_search", "codebase_trace"}
        missing = required - names
        if missing:
            raise RuntimeError(f"MCP Lab graph gateway tools missing: {sorted(missing)}")
        if {"index_repository", "delete_project", "manage_adr", "ingest_traces"} & names:
            raise RuntimeError("MCP Lab exposed an upstream Codebase Memory maintenance tool")

        paths = ["src/mcp_lab/components.py", "src/mcp_lab/server.py"]
        context = await asyncio.wait_for(client.call_tool(
            "dev_workspace_context", {"workspace_id": workspace_id, "coverage_paths": paths},
        ), timeout=90)
        data = context.structured_content or {}
        if (context.is_error or data.get("git", {}).get("head_sha") != expected_head_sha
                or data.get("codebase", {}).get("verified_coverage") != paths
                or "codebase_trace" not in data.get("next_tools", [])):
            raise RuntimeError("Agent orientation did not validate the current Scout coverage")

        search = await asyncio.wait_for(
            client.call_tool(
                "codebase_search",
                {
                    "workspace_id": workspace_id,
                    "query": "component_summaries",
                    "coverage_paths": ["src/mcp_lab/components.py", "src/mcp_lab/server.py"],
                    "limit": 5,
                },
            ),
            timeout=90,
        )
        if search.is_error:
            raise RuntimeError("MCP Lab freshness-gated Scout search failed")
        search_text = mcp_result_text(search)
        if (
            "component_summaries" not in search_text
            or expected_head_sha not in search_text
            or "src/mcp_lab/components.py" not in search_text
        ):
            raise RuntimeError(
                "MCP Lab Scout search omitted the indexed symbol, exact revision or verified path: "
                f"{search_text[:3000]}"
            )

        trace = await asyncio.wait_for(
            client.call_tool(
                "codebase_trace",
                {
                    "workspace_id": workspace_id,
                    "function_name": "component_summaries",
                    "coverage_paths": ["src/mcp_lab/components.py", "src/mcp_lab/server.py"],
                    "direction": "inbound",
                    "depth": 3,
                    "limit": 10,
                },
            ),
            timeout=90,
        )
        if trace.is_error:
            raise RuntimeError("MCP Lab freshness-gated Scout trace failed")
        trace_text = mcp_result_text(trace)
        if (
            "component_summaries" not in trace_text
            or expected_head_sha not in trace_text
            or "navigation_only" not in trace_text
        ):
            raise RuntimeError(
                "MCP Lab Scout trace omitted the indexed symbol, exact revision or navigation-only marker: "
                f"{trace_text[:3000]}"
            )


def verify_incremental_rebuild_recovery(
    binary: Path,
    product_root: Path,
    base_env: dict[str, str],
) -> None:
    """Exercise stale gating, failed-index recovery, incremental reindex and full rebuild."""
    from mcp_lab.codebase import _env

    with tempfile.TemporaryDirectory(prefix="mcp-lab-cbm-reindex-") as temporary:
        workspace = Path(temporary) / "workspace"
        (workspace / "src").mkdir(parents=True)
        run(["git", "init", "-q", "-b", "main", str(workspace)], cwd=product_root, env=base_env)
        run(["git", "config", "user.name", "MCP Lab Index Fixture"], cwd=workspace, env=base_env)
        run(["git", "config", "user.email", "index@example.invalid"], cwd=workspace, env=base_env)
        source = workspace / "src" / "probe.py"
        source.write_text("def mcp_lab_original_probe():\n    return 'original'\n", encoding="utf-8")
        run(["git", "add", "src/probe.py"], cwd=workspace, env=base_env)
        run(["git", "commit", "-qm", "Initial index fixture"], cwd=workspace, env=base_env)

        registered = json.loads(run(
            ["mcp-lab", "--root", str(product_root), "workspace", "add", "cbm-reindex-fixture", str(workspace)],
            cwd=product_root,
            env=base_env,
        ))
        workspace_id = registered["id"]
        project_id = "mcp-lab-" + hashlib.sha256(os.fsencode(str(workspace.resolve()))).hexdigest()[:16]
        receipt_path = (
            product_root / ".state" / "codebase-memory" / "receipts" / f"{project_id}.json"
        )

        def index(mode: str) -> dict[str, Any]:
            payload = json.loads(run(
                [
                    "mcp-lab", "--root", str(product_root), "codebase", "index", workspace_id,
                    "--mode", mode, "--coverage-path", "src/probe.py",
                ],
                cwd=product_root,
                env=base_env,
                timeout=900,
            ))
            receipt = payload.get("receipt")
            if not isinstance(receipt, dict) or not receipt_path.is_file():
                raise RuntimeError(f"managed {mode} index did not publish its receipt")
            return receipt

        def status() -> dict[str, Any]:
            return json.loads(run(
                [
                    "mcp-lab", "--root", str(product_root), "codebase", "status", workspace_id,
                    "--coverage-path", "src/probe.py",
                ],
                cwd=product_root,
                env=base_env,
            ))

        def expect_index_rejected() -> str:
            completed = subprocess.run(
                [
                    "mcp-lab", "--root", str(product_root), "codebase", "index", workspace_id,
                    "--mode", "fast", "--coverage-path", "src/probe.py",
                ],
                cwd=product_root,
                env=base_env,
                text=True,
                capture_output=True,
                timeout=60,
                check=False,
            )
            if completed.returncode == 0:
                raise RuntimeError("dirty-workspace reindex unexpectedly succeeded")
            return completed.stderr

        def verify_symbol(symbol: str) -> None:
            fixture_env = dict(base_env)
            fixture_env.update(_env(product_root, workspace))
            search = cli_tool(
                binary,
                cwd=workspace,
                env=fixture_env,
                name="search_graph",
                arguments={"project": project_id, "query": symbol, "limit": 5, "format": "json"},
            )
            if symbol not in result_text(search):
                raise RuntimeError(f"Codebase Memory graph did not return updated symbol {symbol}")

        first = index("fast")
        first_receipt = receipt_path.read_bytes()
        if first.get("index_mode") != "fast":
            raise RuntimeError("initial managed index did not record fast mode")
        verify_symbol("mcp_lab_original_probe")

        source.write_text("def mcp_lab_uncommitted_probe():\n    return 'uncommitted'\n", encoding="utf-8")
        failure = expect_index_rejected()
        if "dirty Git working tree" not in failure:
            raise RuntimeError(f"dirty-workspace index failed for an unexpected reason: {failure[-2000:]}")
        if receipt_path.read_bytes() != first_receipt:
            raise RuntimeError("rejected dirty-workspace index replaced the last good receipt")
        stale = status()
        if stale.get("fresh") is not False or "working_tree_dirty" not in stale.get("reasons", []):
            raise RuntimeError(f"dirty workspace did not invalidate its index receipt: {stale}")

        run(["git", "checkout", "--", "src/probe.py"], cwd=workspace, env=base_env)
        recovered = index("full")
        if (
            recovered.get("index_mode") != "full"
            or recovered.get("git_head_sha") != first.get("git_head_sha")
            or status().get("fresh") is not True
        ):
            raise RuntimeError("full rebuild of the restored working tree did not recover fresh graph status")
        verify_symbol("mcp_lab_original_probe")

        source.write_text("def mcp_lab_incremental_probe():\n    return 'incremental'\n", encoding="utf-8")
        run(["git", "add", "src/probe.py"], cwd=workspace, env=base_env)
        run(["git", "commit", "-qm", "Change indexed symbol"], cwd=workspace, env=base_env)
        stale = status()
        if stale.get("fresh") is not False or "git_revision_mismatch" not in stale.get("reasons", []):
            raise RuntimeError(f"new Git revision did not stale its prior index receipt: {stale}")

        async def verify_stale_graph_is_blocked() -> None:
            params = StdioServerParameters(
                command="mcp-lab",
                args=["--root", str(product_root), "server", "run"],
                env=base_env,
                cwd=str(product_root),
            )
            async with Client(params) as client:
                result = await asyncio.wait_for(
                    client.call_tool(
                        "codebase_search",
                        {
                            "workspace_id": workspace_id,
                            "query": "mcp_lab_incremental_probe",
                            "coverage_paths": ["src/probe.py"],
                            "limit": 5,
                        },
                    ),
                    timeout=90,
                )
                if not result.is_error:
                    raise RuntimeError("stale-revision graph search was not blocked")

        asyncio.run(verify_stale_graph_is_blocked())
        incremental = index("fast")
        if incremental.get("index_mode") != "fast" or incremental.get("git_head_sha") != run(
            ["git", "rev-parse", "HEAD"], cwd=workspace, env=base_env
        ):
            raise RuntimeError("incremental reindex did not record the changed Git revision")
        if status().get("fresh") is not True:
            raise RuntimeError("incremental reindex did not restore fresh status")
        verify_symbol("mcp_lab_incremental_probe")

        rebuilt = index("full")
        if rebuilt.get("index_mode") != "full" or status().get("fresh") is not True:
            raise RuntimeError("full rebuild did not preserve a fresh managed receipt")
        verify_symbol("mcp_lab_incremental_probe")


def main() -> int:
    binary_value = os.environ.get("CBM_BIN")
    workspace_value = os.environ.get("GITHUB_WORKSPACE")
    if not binary_value or not workspace_value:
        raise SystemExit("CBM_BIN and GITHUB_WORKSPACE are required")

    binary = Path(binary_value).resolve()
    repo = Path(workspace_value).resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit("CBM_BIN is not an executable file")

    version = run([str(binary), "--version"], cwd=repo, env=os.environ.copy())
    if "0.12.1" not in version:
        raise RuntimeError(f"portable binary version does not match pinned 0.12.1: {version}")

    from mcp_lab.codebase import _env

    state = repo / ".state" / "codebase-memory"
    project_id = "mcp-lab-" + hashlib.sha256(os.fsencode(str(repo))).hexdigest()[:16]

    # Each run owns its own registry. The checkout is reusable, so a workspace
    # left behind by an earlier run would collide on name with the reindex
    # fixture and strand the whole check. The graph state and revision receipts
    # stay under the product root, which is what this smoke asserts.
    registry_home = tempfile.TemporaryDirectory(prefix="mcp-lab-cbm-ci-")
    registry = Path(registry_home.name) / "registry"
    registry.mkdir(mode=0o700)

    env = os.environ.copy()
    env.update(_env(repo, repo))
    env["PATH"] = os.environ.get("PATH", os.defpath)
    env.update(
        {
            "MCP_LAB_STATE_DIR": str(registry),
            "MCP_LAB_ROOT": str(repo),
        }
    )

    try:
        git_head_before = run(["git", "rev-parse", "HEAD"], cwd=repo, env=env)
        expected_head_sha = env.get("GITHUB_SHA")
        if expected_head_sha and git_head_before != expected_head_sha:
            raise RuntimeError(
                f"Codebase Memory checkout does not match the workflow revision: "
                f"HEAD={git_head_before}, GITHUB_SHA={expected_head_sha}"
            )
        git_status_before = run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=repo,
            env=env,
        )
        if git_status_before:
            raise RuntimeError(
                f"Codebase Memory must index a clean checkout, found: {git_status_before}"
            )

        # Register the checkout explicitly; managed index operations resolve this ID.
        registered = json.loads(run(
            ["mcp-lab", "--root", str(repo), "workspace", "add", "mcp-lab-ci", str(repo)],
            cwd=repo,
            env=env,
        ))
        workspace_id = registered["id"]

        # MCP Lab owns the revision receipt; Codebase Memory remains the graph authority.
        run(
            [
                "mcp-lab", "--root", str(repo), "codebase", "index", workspace_id,
                "--mode", "fast",
                "--coverage-path", "src/mcp_lab/components.py",
                "--coverage-path", "src/mcp_lab/server.py",
            ],
            cwd=repo,
            env=env,
            timeout=900,
        )
        receipt_status = json.loads(run(
            [
                "mcp-lab", "--root", str(repo), "codebase", "status", workspace_id,
                "--coverage-path", "src/mcp_lab/components.py", "--require-fresh",
            ],
            cwd=repo,
            env=env,
        ))
        if not receipt_status.get("fresh"):
            raise RuntimeError(f"MCP Lab did not confirm a fresh index receipt: {receipt_status}")
        status = cli_tool(
            binary,
            cwd=repo,
            env=env,
            name="index_status",
            arguments={"project": project_id, "verbose": True, "format": "json"},
        )
        search = cli_tool(
            binary,
            cwd=repo,
            env=env,
            name="search_graph",
            arguments={
                "project": project_id,
                "query": "component_summaries",
                "limit": 5,
                "format": "json",
            },
        )
        coverage = cli_tool(
            binary,
            cwd=repo,
            env=env,
            name="check_index_coverage",
            arguments={
                "project": project_id,
                "paths": ["src/mcp_lab/components.py"],
                "format": "json",
            },
        )

        status_text = result_text(status)
        if project_id not in status_text:
            raise RuntimeError("one-shot index_status did not find mcp-lab-ci")
        if str(repo) not in status_text or git_head_before not in status_text or "head_sha" not in status_text:
            raise RuntimeError(
                f"one-shot index_status did not confirm the exact Git checkout: {status_text[:3000]}"
            )
        search_text = result_text(search)
        if "component_summaries" not in search_text:
            raise RuntimeError("one-shot search_graph did not find component_summaries")
        assert_exact_coverage_response(
            structured_payload(coverage),
            "src/mcp_lab/components.py",
        )

        asyncio.run(verify_scout_mcp(binary, repo, env, git_head_before, project_id))
        asyncio.run(verify_mcp_lab_gateway(repo, env, workspace_id, git_head_before))
        verify_incremental_rebuild_recovery(binary, repo, env)

        git_head_after = run(["git", "rev-parse", "HEAD"], cwd=repo, env=env)
        git_status_after = run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=repo,
            env=env,
        )
        if git_head_after != git_head_before:
            raise RuntimeError(
                f"Codebase Memory checkout HEAD changed during indexing: "
                f"before={git_head_before}, after={git_head_after}"
            )
        if git_status_after:
            raise RuntimeError(
                f"Codebase Memory changed the clean repository working tree: {git_status_after}"
            )

        print(
            "Codebase Memory 0.12.1: MCP Lab-owned exact-revision receipt, clean Git workspace, "
            "fast index, graph search, trace, fresh coverage, Core Scout proxy and read-only scout MCP profile: PASS"
        )
        print("Codebase Memory incremental reindex, full rebuild and stale-index recovery: PASS")
        print(f"Indexed project: {project_id}; Git SHA: {git_head_before}")
        return 0
    finally:
        subprocess.run(
            [str(binary), "daemon", "stop"],
            cwd=repo,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        registry_home.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
