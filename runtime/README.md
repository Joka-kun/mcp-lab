# MCP Lab Core Runtime

This directory contains the canonical MCP Lab server.

## Runtime contract

- Official MCP Python SDK: **2.3.0**, installed from the universal SHA-256 lock at `requirements.lock`.
- Default transport: MCP STDIO. No public listener is opened by the Core.
- Entrypoint: `python /workspace/runtime/server.py`, launched through the project-local operator CLI.
- Supported profiles: `core`, `developer`, `infrastructure`, `full`.
- The first Core slice exposes exactly two read-only tools: `health` and `capabilities`.

## Security boundary

The Core does not expose arbitrary shell execution, host filesystem browsing, Docker socket access, environment dumps, secret reads, or mutating operations. The capability inventory reports only tools implemented in this build; planned Developer and Infrastructure capabilities are not advertised as available.

The SDK lock is regenerated with the repository's pinned uv compiler and compared byte-for-byte in CI. Do not hand-edit dependency hashes or install floating package versions.

## Verification

The CI suite runs the Core contract tests in an isolated SDK 2.3.0 environment and launches the actual runtime image through `scripts/verify_runtime.py`. The acceptance gate requires exactly two discoverable tools over real STDIO.

This is the Core foundation, not a claim that the Developer profile, Infrastructure profile, or production deployment is complete.
