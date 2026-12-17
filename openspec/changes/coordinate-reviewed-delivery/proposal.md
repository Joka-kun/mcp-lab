# Proposal: Coordinate reviewed delivery

## Why

Verified runs can be independently reviewed and published, but coordinating multiple candidates safely requires a workspace-scoped view of eligible runs and a serialized, evidence-gated delivery path.

## What changes

Add a coordinator workflow that inventories verified runs through `dev_queue`, supports cursor-based inventory and paged previews of approved candidates, then integrates an exact candidate tree in isolation and re-verifies it before delivery. Bind review and deduplication to the base revision and tree; expose stale and conflict conditions without exposing tokens. Protect a live claim in the same process, reject blocked tasks, and require gated main/production evidence and rollback readiness.

## Capabilities and impact

Adds coordinated reviewed delivery while preserving existing review/publication confirmation boundaries. Implementation is staged: behavior and tests first, CI qualification next, and rollout only after separate confirmation.
