## Context

Base `cbc2d133e538351115200b7938591ea72e09f730165ef9b11b65deb228a8f973`. Beads `mcplab-bb5ddd5cd3daafe4` blocks `mcplab-0e9ae6f627db5f1f`. Local CI selected. Work directly on a local branch by operator request. No publication or deployment.

## Decisions

Keep initialization cheap. After explicit selection, compose existing Git, metadata, Codebase Memory, profile and Beads reads. Surface native readiness, prerequisite and reverse links and route to the existing OpenSpec and queue tools. Avoid a second dependency index. Restrict source navigation to full access. Treat GitHub Issues as optional and gate its operator query on repository metadata. Keep native process byte/time bounds. Use the existing verified backup path and require explicit consent for MCP restore.

## Risks and verification

Workspace data can change between calls. Treat orientation as a snapshot and repeat authorization and readiness checks at claim. Verify with hermetic unit and MCP clients, native adapter smoke tests, strict OpenSpec validation and the project CI driver in a disposable checkout. No production recovery exercise.

## Durable handoff

Extend local revision 65fef55f1d0ad33ddc3f8b7b50fdfb1745b4cbf730062fba35164c9d9adc7f40. Beads retains ownership and dependencies. SQLite stores versioned checkpoint metadata on the existing run. Private run files hold optional unverified patch bytes. Discovery exposes identifiers and progress flags, never tokens or draft contents. Only the current owner with the matching attempt can retrieve or replace a draft. Fence the attempt before conditional native unclaim. A crash uses normal lease expiry and claim, never a forced takeover. A changed base requires reconciliation. Combine separately reviewed candidates with the existing preview and fresh verification.

No human transfer is required. Agents checkpoint during work and release on a planned stop. Every admitted MCP patch also stages a checkpoint before verification. A successful claim returns the checkpoint automatically. A live lease blocks competitors. A replacement agent can retry the same claim after expiry. Text still inside a disconnected model cannot be recovered.
