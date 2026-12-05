from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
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
        coverage_text = "\n".join(
            block.text for block in coverage.content if hasattr(block, "text")
        )
        if "src/mcp_lab/components.py" not in coverage_text:
            raise RuntimeError(
                f"MCP coverage response did not include the requested source file: {coverage_text[:2000]}"
            )
        if "metadata_match" not in coverage_text:
            raise RuntimeError(
                "MCP coverage did not confirm that the indexed source metadata matches the checkout: "
                f"{coverage_text[:3000]}"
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


async def verify_mcp_lab_proxy(
    repo: Path, env: dict[str, str], workspace_id: str, expected_head_sha: str
) -> None:
    """Exercise the canonical MCP Lab tools against the fresh graph and stale-worktree gate."""
    params = StdioServerParameters(
        command="mcp-lab",
        args=["--root", str(repo), "server", "run"],
        env=env,
        cwd=str(repo),
    )

    def result_text(result: Any) -> str:
        chunks = [
            block.text for block in getattr(result, "content", [])
            if hasattr(block, "text")
        ]
        structured = getattr(result, "structured_content", None)
        if structured is not None:
            chunks.append(json.dumps(structured, ensure_ascii=False))
        return "\n".join(chunks)

    def result_data(result: Any) -> dict[str, Any]:
        data = getattr(result, "structured_content", None) or {}
        if isinstance(data, dict) and isinstance(data.get("result"), dict) and "git_head_sha" not in data:
            data = data["result"]
        return data if isinstance(data, dict) else {}

    async with Client(params) as client:
        listing = await asyncio.wait_for(client.list_tools(), timeout=60)
        names = {tool.name for tool in listing.tools}
        required = {"codebase_status", "codebase_search_graph", "codebase_trace_path"}
        if not required.issubset(names):
            raise RuntimeError(f"MCP Lab Core is missing freshness-gated tools: {sorted(required - names)}")

        arguments = {
            "workspace_id": workspace_id,
            "coverage_paths": ["src/mcp_lab/components.py"],
        }
        status = await asyncio.wait_for(
            client.call_tool("codebase_status", arguments),
            timeout=90,
        )
        if status.is_error:
            raise RuntimeError("MCP Lab codebase_status failed")
        status_data = result_data(status)
        if not status_data.get("fresh") or status_data.get("git_head_sha") != expected_head_sha:
            raise RuntimeError(f"MCP Lab did not confirm the exact fresh index receipt: {result_text(status)[:3000]}")

        search = await asyncio.wait_for(
            client.call_tool(
                "codebase_search_graph",
                {
                    **arguments,
                    "query": "component_summaries",
                    "limit": 5,
                },
            ),
            timeout=120,
        )
        if search.is_error:
            raise RuntimeError("MCP Lab freshness-gated codebase_search_graph failed")
        search_text = result_text(search)
        search_data = result_data(search)
        if "component_summaries" not in search_text:
            raise RuntimeError(f"MCP Lab codebase_search_graph did not find the indexed symbol: {search_text[:3000]}")
        if search_data.get("git_head_sha") != expected_head_sha:
            raise RuntimeError("MCP Lab codebase_search_graph did not return the verified Git revision")

        trace = await asyncio.wait_for(
            client.call_tool(
                "codebase_trace_path",
                {
                    **arguments,
                    "function_name": "component_summaries",
                    "direction": "inbound",
                    "depth": 3,
                    "limit": 20,
                },
            ),
            timeout=120,
        )
        if trace.is_error:
            raise RuntimeError("MCP Lab freshness-gated codebase_trace_path failed")
        trace_text = result_text(trace)
        trace_data = result_data(trace)
        if "component_summaries" not in trace_text:
            raise RuntimeError(f"MCP Lab codebase_trace_path did not return the indexed symbol: {trace_text[:3000]}")
        if trace_data.get("git_head_sha") != expected_head_sha:
            raise RuntimeError("MCP Lab codebase_trace_path did not return the verified Git revision")

        probe = repo / "src" / "mcp_lab" / "_mcp_lab_stale_index_probe.py"
        if probe.exists() or probe.is_symlink():
            raise RuntimeError(f"stale-index smoke probe path already exists: {probe}")
        probe.write_text("# temporary stale-index probe\n", encoding="utf-8")
        try:
            stale = await asyncio.wait_for(
                client.call_tool(
                    "codebase_search_graph",
                    {
                        **arguments,
                        "query": "component_summaries",
                        "limit": 5,
                    },
                ),
                timeout=90,
            )
            if not stale.is_error:
                raise RuntimeError("MCP Lab Core allowed a graph query against a dirty workspace")
            stale_text = result_text(stale).lower()
            if "working_tree_dirty" not in stale_text and "stale" not in stale_text:
                raise RuntimeError(f"stale-index rejection lacked a useful reason: {stale_text[:2000]}")
        finally:
            probe.unlink(missing_ok=True)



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

    state = repo / ".state" / "codebase-memory"
    home = state / "home"
    cache = state / "cache"
    runtime = state / "runtime"
    for directory in (home, cache, runtime):
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o700)
    project_id = "mcp-lab-" + hashlib.sha256(os.fsencode(str(repo))).hexdigest()[:16]

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "CBM_CACHE_DIR": str(cache),
            "CBM_RUNTIME_DIR": str(runtime),
            "CBM_ALLOWED_ROOT": str(repo),
            "TMPDIR": str(runtime),
            "CBM_LOG_LEVEL": "warn",
            "MCP_LAB_ROOT": str(repo),
            "MCP_LAB_STATE_DIR": str(state / "registry"),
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
                "--mode", "fast", "--coverage-path", "src/mcp_lab/components.py",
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
        coverage_text = result_text(coverage)
        if "src/mcp_lab/components.py" not in coverage_text or "metadata_match" not in coverage_text:
            raise RuntimeError(
                f"one-shot coverage did not confirm the requested fresh source file: {coverage_text[:3000]}"
            )

        asyncio.run(verify_scout_mcp(binary, repo, env, git_head_before, project_id))
        asyncio.run(verify_mcp_lab_proxy(repo, env, workspace_id, git_head_before))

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
            "fast index, exact-revision receipt, direct scout profile and freshness-gated MCP Lab graph proxy: PASS"
        )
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


if __name__ == "__main__":
    raise SystemExit(main())
