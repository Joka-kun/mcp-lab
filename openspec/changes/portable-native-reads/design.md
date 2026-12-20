# Design

Use the existing private staging and bounded inventory helpers. Copy only the pinned Beads configuration, metadata and embedded Dolt tree. Compare source inventories before and after the copy and compare the staged inventory before invoking the native CLI. Reject links, unexpected mounts inside the Dolt tree, oversized state and changed files. Remove the private stage on exit.

When the full Git worktree scan fails, validate each tracked path without following symlinks or crossing mounts. Collect tracked-only status excluding the separately mounted .beads tree and explicitly mark the result and diff statistics truncated. Preserve all existing Git configuration and index checks.
