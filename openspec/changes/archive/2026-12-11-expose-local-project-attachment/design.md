# Design

Keep the canonical MCP server and SQLite registry. Preserve the running Core source at d4671166 and local base 9c8e9756 while carrying forward PR head 3163c12.

Configure one read-only catalog with `MCP_LAB_PROJECTS_ROOT`. Discovery is explicit, examines at most two directory levels and 1024 entries, skips hidden paths and symlinks, and stops descending at a Git marker. Validate ordinary Git roots before reporting them, and revalidate the selected root on attach. Catalog discovery supports ordinary repositories with a local .git directory. The explicit local CLI continues to support linked worktrees under its existing Git checks.

Reuse the project service for registration, including project/workspace identity checks and idempotent transactions. The project-management mode adds only project attach to the read-only tool inventory. It requires the configured catalog and rejects paths outside it. Existing full and read-only callers keep their established permissions. Hosting and client catalog refresh require a standalone authenticated connection to the project-management profile.

Local workflow staging uses a private per-attempt Git config containing the exact registered worktree and its .git directory. This makes the protected values visible to Git upload-pack without granting wildcard trust or changing the checkout.
