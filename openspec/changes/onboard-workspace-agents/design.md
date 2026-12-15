## Context

Base `cbc2d133e538351115200b7938591ea72e09f730165ef9b11b65deb228a8f973`. Beads `mcplab-bb5ddd5cd3daafe4` blocks `mcplab-0e9ae6f627db5f1f`. Local CI selected. Work directly on a local branch by operator request. No publication or deployment.

## Decisions

Keep initialization cheap. After explicit selection, compose existing Git, metadata, Codebase Memory, profile and Beads reads. Surface native readiness, prerequisite and reverse links and route to the existing OpenSpec and queue tools. Avoid a second dependency index. Restrict source navigation to full access. Treat GitHub Issues as optional and gate its operator query on repository metadata. Keep native process byte/time bounds. Use the existing verified backup path and require explicit consent for MCP restore.

## Risks and verification

Workspace data can change between calls. Treat orientation as a snapshot and repeat authorization and readiness checks at claim. Verify with hermetic unit and MCP clients, native adapter smoke tests, strict OpenSpec validation and the project CI driver in a disposable checkout. No production recovery exercise.
