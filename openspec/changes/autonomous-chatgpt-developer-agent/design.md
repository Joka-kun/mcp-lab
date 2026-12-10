# Design: Autonomous ChatGPT Developer Agent

## Product contract

ChatGPT is the engineering agent. MCP Lab is the bounded execution and integration environment. A normal request should not require the user to create Beads issues, OpenSpec changes or index jobs manually.

## Ownership boundaries

- Beads is the sole source of engineering task identity, dependencies, priority, status and native ownership.
- OpenSpec is the sole source of requirements, proposals, designs, change tasks and spec lifecycle.
- Codebase Memory is a derived graph. Its receipt must match the exact clean Git revision and requested coverage.
- Superpowers provides pinned instructions. MCP Lab serves verified skill text; it never executes skill content.
- Git owns source history and candidate trees.
- SQLite owns only MCP Lab run, attempt, lease and receipt metadata.

## Beads API

Use the existing _reader and _writer contexts and fixed native bd argv. Do not expose arbitrary CLI arguments.

- Search is bounded and returns only a small task projection.
- Create uses a caller-supplied idempotency key mapped to a deterministic repository-prefix ID. A retry reads and verifies the existing task instead of creating a duplicate.
- Update requires expected status and assignee and uses native conditional update flags. Closing a task remains reserved for the existing verified dev_complete flow.
- Dependency changes validate both native task IDs and use the native dependency graph, preserving cycle checks.

## Operator-owned worker/test profiles

The canonical MCP server reads `MCP_LAB_TEST_PROFILES_JSON`, a bounded JSON object configured by the operator. Each profile contains only a worker image reference and a fixed argv list. `MCP_LAB_DEFAULT_TEST_PROFILE` may select the default. The read-only `dev_test_profiles` tool lists the allowlist; `dev_claim` accepts only a profile ID and resolves the image/argv server-side. The MCP schema never accepts arbitrary model-supplied worker images, check commands, executors or local patch paths. The Docker Compose service passes these environment variables through but does not invent a default profile. Before running argv, the worker sets `MCP_LAB_ROOT` to the staged `/tmp/work` checkout and `MCP_LAB_STATE_DIR` to ephemeral writable `/tmp/mcp-lab-state`, never the image's baked-in product root or persistent state. Missing or invalid configuration fails closed.

## OpenSpec authoring

Use the existing pinned native CLI for new change, instructions, list, show and validate. Artifact content is written only to allowlisted paths under one registered workspace. The writer uses a directory-FD chain with no-follow semantics, atomic replacement, size limits and expected SHA-256 compare-and-swap. It never accepts arbitrary paths or command strings. Archive continues to require explicit confirmation and native validation.

## Superpowers skills

Vendor only the required upstream skill documents from the exact commit already pinned in versions/components.lock.json, preserving the upstream MIT license. The manifest records each allowlisted skill path and Git blob SHA. MCP list/read operations verify the manifest pin and Git blob identity before returning content. The server never executes instructions or code from a skill.

## Codebase Memory

Expose read-only status from the existing receipt verifier. Add a bounded index operation that:
- resolves a registered workspace ID;
- requires a caller-supplied expected Git HEAD;
- rejects dirty worktrees;
- uses the existing indexer and receipt format;
- returns the resulting exact revision and coverage.

Graph search remains fail-closed unless the receipt and requested coverage are fresh. No delete/maintenance operations are exposed.

## Security and failure behavior

- All project operations require a registered workspace ID.
- No arbitrary paths, shell, executable, bd argv, OpenSpec argv or host access.
- Beads mutations are idempotent or conditional; native task ownership remains authoritative.
- OpenSpec writes reject traversal, symlinks, hardlinks, oversized content and stale hashes.
- Skill reads are allowlisted and content-hash checked.
- Codebase indexing requires a clean exact revision and does not modify source files.
- Errors are typed and fail closed. No fallback to a second registry or stale graph.

## Rollout

Implement the upstream adapters and tests first. Then expose them in the canonical full MCP profile, qualify the reduced read-only profile, run native Beads/OpenSpec/Codebase smoke fixtures and finally verify the actual built MCP catalog. Do not treat a different installed Home Lab connector as evidence for MCP Lab.
