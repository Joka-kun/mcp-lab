"""Freshness-gated, read-only Codebase Memory tools for the canonical MCP server."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from mcp_lab.codebase import CodebaseMemoryError, fresh_scout_context, index_status

_SCOUT_TIMEOUT_SECONDS = 90
_MAX_QUERY_LENGTH = 2_000


def _coverage_paths(values: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)) or not values:
        raise CodebaseMemoryError("provide at least one repository-relative coverage path")
    if len(values) > 50:
        raise CodebaseMemoryError("at most 50 coverage paths may be verified per graph request")
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise CodebaseMemoryError("coverage paths must be non-empty strings")
    return tuple(dict.fromkeys(values))


def _freshness(receipt: dict[str, Any], coverage_paths: tuple[str, ...]) -> dict[str, Any]:
    return {
        "status": "fresh",
        "git_head_sha": receipt["git_head_sha"],
        "indexed_at": receipt["indexed_at"],
        "index_mode": receipt["index_mode"],
        "verified_coverage_paths": list(coverage_paths),
    }


def _result_payload(result: Any) -> Any:
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        if isinstance(structured, dict) and isinstance(structured.get("result"), dict):
            return structured["result"]
        return structured
    content = getattr(result, "content", None) or []
    return [
        {"type": getattr(item, "type", "text"), "text": getattr(item, "text", "")}
        for item in content
    ]


def codebase_status(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Return sanitized receipt freshness without exposing local filesystem paths."""
    requested = tuple(coverage_paths)
    result = index_status(product_root, workspace_id, coverage_paths=requested)
    receipt = result.get("receipt") or {}
    return {
        "status": result["status"],
        "fresh": result["fresh"],
        "reasons": result["reasons"],
        "git_head_sha": receipt.get("git_head_sha"),
        "indexed_at": receipt.get("indexed_at"),
        "index_mode": receipt.get("index_mode"),
        "recorded_coverage_paths": sorted((receipt.get("coverage") or {}).keys()),
        "verified_coverage_paths": list(requested) if result["fresh"] else [],
    }


async def _call_scout(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: list[str] | tuple[str, ...],
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    requested = _coverage_paths(coverage_paths)
    binary, workspace, env, project_id, receipt = fresh_scout_context(
        product_root, workspace_id, coverage_paths=requested
    )
    params = StdioServerParameters(
        command=str(binary),
        args=["--tool-profile=scout"],
        env=env,
        cwd=str(workspace),
    )
    try:
        async with Client(params) as client:
            result = await asyncio.wait_for(
                client.call_tool(tool_name, {"project": project_id, **arguments}),
                timeout=_SCOUT_TIMEOUT_SECONDS,
            )
    except asyncio.TimeoutError as exc:
        raise CodebaseMemoryError(
            f"Codebase Memory scout {tool_name} timed out after {_SCOUT_TIMEOUT_SECONDS}s"
        ) from exc
    except CodebaseMemoryError:
        raise
    except Exception as exc:
        raise CodebaseMemoryError(
            f"Codebase Memory scout {tool_name} failed: {type(exc).__name__}"
        ) from exc

    if getattr(result, "is_error", False):
        raise CodebaseMemoryError(f"Codebase Memory scout {tool_name} returned an MCP error")
    return {
        "status": "ok",
        "freshness": _freshness(receipt, requested),
        "result": _result_payload(result),
    }


async def search_graph(
    product_root: Path,
    workspace_id: str,
    *,
    query: str,
    coverage_paths: list[str] | tuple[str, ...],
    limit: int = 5,
) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip() or len(query) > _MAX_QUERY_LENGTH:
        raise CodebaseMemoryError(f"query must contain 1–{_MAX_QUERY_LENGTH} characters")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise CodebaseMemoryError("search limit must be an integer between 1 and 50")
    return await _call_scout(
        product_root,
        workspace_id,
        coverage_paths=coverage_paths,
        tool_name="search_graph",
        arguments={"query": query.strip(), "limit": limit, "format": "json"},
    )


async def trace_path(
    product_root: Path,
    workspace_id: str,
    *,
    function_name: str,
    coverage_paths: list[str] | tuple[str, ...],
    direction: str = "inbound",
    depth: int = 3,
    limit: int = 20,
) -> dict[str, Any]:
    if not isinstance(function_name, str) or not function_name.strip() or len(function_name) > 512:
        raise CodebaseMemoryError("function_name must contain 1–512 characters")
    if direction not in {"inbound", "outbound"}:
        raise CodebaseMemoryError("trace direction must be inbound or outbound")
    if type(depth) is not int or not 1 <= depth <= 10:
        raise CodebaseMemoryError("trace depth must be an integer between 1 and 10")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise CodebaseMemoryError("trace limit must be an integer between 1 and 100")
    return await _call_scout(
        product_root,
        workspace_id,
        coverage_paths=coverage_paths,
        tool_name="trace_path",
        arguments={
            "function_name": function_name.strip(),
            "direction": direction,
            "depth": depth,
            "limit": limit,
        },
    )
