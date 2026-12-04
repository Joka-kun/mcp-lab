from __future__ import annotations

import asyncio
import json
import os
import shutil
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


async def verify_scout_mcp(binary: Path, repo: Path, env: dict[str, str]) -> None:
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
                {"project": "mcp-lab-ci", "format": "json"},
            ),
            timeout=90,
        )
        if status.is_error:
            raise RuntimeError("Codebase Memory MCP index_status failed after indexing")
        status_text = "\n".join(
            block.text for block in status.content if hasattr(block, "text")
        )
        if "mcp-lab-ci" not in status_text:
            raise RuntimeError(f"MCP index_status did not resolve the indexed project: {status_text[:2000]}")

        coverage = await asyncio.wait_for(
            client.call_tool(
                "check_index_coverage",
                {
                    "project": "mcp-lab-ci",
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

        search = await asyncio.wait_for(
            client.call_tool(
                "search_graph",
                {
                    "project": "mcp-lab-ci",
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


def main() -> int:
    binary_value = os.environ.get("CBM_BIN")
    workspace_value = os.environ.get("GITHUB_WORKSPACE")
    runner_temp_value = os.environ.get("RUNNER_TEMP")
    if not binary_value or not workspace_value or not runner_temp_value:
        raise SystemExit("CBM_BIN, GITHUB_WORKSPACE and RUNNER_TEMP are required")

    binary = Path(binary_value).resolve()
    repo = Path(workspace_value).resolve()
    runner_temp = Path(runner_temp_value).resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit("CBM_BIN is not an executable file")

    version = run([str(binary), "--version"], cwd=repo, env=os.environ.copy())
    if "0.12.1" not in version:
        raise RuntimeError(f"portable binary version does not match pinned 0.12.1: {version}")

    home = runner_temp / "cbm-home"
    cache = runner_temp / "cbm-cache"
    runtime = Path(tempfile.mkdtemp(prefix="cbm-ci-", dir="/tmp"))
    home.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    runtime.chmod(0o700)

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "CBM_CACHE_DIR": str(cache),
            "CBM_RUNTIME_DIR": str(runtime),
            "CBM_ALLOWED_ROOT": str(repo),
            "CBM_LOG_LEVEL": "warn",
        }
    )

    try:
        git_status_before = run(["git", "status", "--porcelain"], cwd=repo, env=env)

        # Keep the disposable daemon inert; indexing below is an explicit one-shot operation.
        for key in ("watcher_enabled", "auto_watch", "auto_index"):
            run([str(binary), "config", "set", key, "false"], cwd=repo, env=env)

        indexed = cli_tool(
            binary,
            cwd=repo,
            env=env,
            name="index_repository",
            arguments={
                "repo_path": str(repo),
                "name": "mcp-lab-ci",
                "mode": "fast",
                "persistence": False,
            },
        )
        status = cli_tool(
            binary,
            cwd=repo,
            env=env,
            name="index_status",
            arguments={"project": "mcp-lab-ci", "format": "json"},
        )
        search = cli_tool(
            binary,
            cwd=repo,
            env=env,
            name="search_graph",
            arguments={
                "project": "mcp-lab-ci",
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
                "project": "mcp-lab-ci",
                "paths": ["src/mcp_lab/components.py"],
                "format": "json",
            },
        )

        if "mcp-lab-ci" not in json.dumps(status, ensure_ascii=False):
            raise RuntimeError("one-shot index_status did not find mcp-lab-ci")
        if "component_summaries" not in json.dumps(search, ensure_ascii=False):
            raise RuntimeError("one-shot search_graph did not find component_summaries")
        if "src/mcp_lab/components.py" not in json.dumps(coverage, ensure_ascii=False):
            raise RuntimeError("one-shot coverage did not report the requested source file")

        asyncio.run(verify_scout_mcp(binary, repo, env))

        # Compare with the pre-index baseline: pip editable installs may already have
        # created src/mcp_lab.egg-info, which is unrelated to Codebase Memory.
        git_status_after = run(["git", "status", "--porcelain"], cwd=repo, env=env)
        if git_status_after != git_status_before:
            raise RuntimeError(
                "Codebase Memory changed the repository working tree: "
                f"before={git_status_before!r}, after={git_status_after!r}"
            )

        print(
            "Codebase Memory 0.12.1: checksum-pinned binary, fast index, status, "
            "graph search, coverage and read-only scout MCP profile: PASS"
        )
        print(f"Indexed project: mcp-lab-ci; one-shot index response bytes: {len(json.dumps(indexed))}")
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
        shutil.rmtree(runtime, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
