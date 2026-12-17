# ADR 0016: Harden Codebase Memory freshness receipt boundaries

- **Status:** Accepted
- **Date:** 2026-12-05
- **Related:** ADR 0012 — Codebase Memory index freshness; ADR 0014 — local workspace registry

## Context

The Codebase Memory receipt is an input to the freshness decision that controls whether graph evidence may be treated as current. A malformed file, symlink, special file, weak filesystem permissions or repository-configured Git helper must not be able to block the CLI, redirect state access or make stale evidence appear trustworthy.

## Decision

- Create MCP Lab project-local state directories with owner-only mode 0700. Inspect directories through file descriptors opened with O_DIRECTORY and O_NOFOLLOW; verify they are directories owned by the current user. When creating state, harden an existing current-user-owned directory to 0700. Read-only status checks reject broader permissions rather than silently changing them.
- Open receipt files with O_NOFOLLOW and O_NONBLOCK, then inspect the opened descriptor. Accept only regular files owned by the current user, with exact mode 0600 and size at or below the receipt limit. Read to EOF in a bounded loop rather than assuming one read returns the entire file. This also rejects FIFOs and other special files without blocking.
- Require the complete known schema-v1 field set. Validate the project identity, absolute canonical root, Git object ID, clean-tree digest, pinned component/artifact/binary digests, index mode, timezone-aware timestamp and repository-relative verified coverage paths. Unknown fields or malformed values fail closed.
- Before replacing an existing receipt, require it to be a current-user-owned regular file with exact mode 0600. Write to a same-directory temporary file, fsync it, atomically replace the receipt and fsync the containing directory.
- Protect the index lock with O_NOFOLLOW, O_NONBLOCK, descriptor type/owner checks and mode 0600.
- Run Git snapshot commands with fixed argv and an explicit environment. Disable repository-configured fsmonitor execution with the command-line setting core.fsmonitor=false. Keep bounded timeouts and output limits.
- Do not silently repair a malformed receipt, trust a symlink, run a repository fsmonitor helper, or add a background watcher.

## Consequences

- A receipt is trusted only when both its content and filesystem metadata satisfy the contract.
- An existing receipt with broad permissions or an unknown schema is rejected; it is not silently rewritten during a status check or reindex.
- Git snapshot capture remains read-only and cannot invoke the repository's configured fsmonitor helper.
- The Codebase Memory graph remains upstream-owned. This ADR hardens MCP Lab's freshness metadata and does not add a second graph or claim that all graph-query paths are already gated.
