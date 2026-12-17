# ADR 0014: MCP Lab-owned local workspace registry

- **Status:** Accepted
- **Date:** 2026-12-05
- **Related:** ADR 0013 — standalone control-plane ownership

## Context

A standalone replacement cannot rely on the previous Home Lab's project registry. It needs a small authoritative place to remember only the workspaces an operator explicitly selects. The registry is product metadata, not a second project database or a source of project contents.

## Decision

- Store workspace metadata in a schema-versioned SQLite database using Python's standard library. The database is embedded local state, not a separate service.
- Default to XDG_STATE_HOME/mcp-lab/state.sqlite3, falling back to ~/.local/state/mcp-lab/state.sqlite3. Allow an explicit absolute MCP_LAB_STATE_DIR override.
- Require the state directory and database to be owned by the current user and restricted to modes 0700 and 0600. Reject symlinks for the state directory/database.
- Register only an operator-supplied existing absolute directory. Resolve it to a canonical path, reject filesystem root, and enforce Unicode-normalized casefold-unique names and unique canonical paths.
- Make registration idempotent for the same name/path pair. Reject conflicting name/path pairs without overwriting existing records.
- Store only ID, display name, canonical path and creation timestamp. Do not scan the host, read project contents, invoke Git, run native tools or contact external services during registration.
- Open the database per operation, use short SQLite transactions and a bounded busy timeout. Do not add a database server, ORM, watcher or connection pool.

## Consequences

- Workspace metadata remains available across MCP Lab restarts and is independent of any installed Home Lab.
- A missing registry starts empty; it is not reconstructed by scanning the host.
- Every future workspace file/process adapter must revalidate the registered root at use time and enforce path/symlink boundaries.
- The registry can later gain profiles and lifecycle metadata through explicit schema migrations without changing upstream task/spec/code-index ownership.
