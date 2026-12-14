# Design: read-only document collections

## Configuration and authority

Define an operator-managed collection as a stable name plus one absolute, explicitly configured root directory. No default roots or discovery are allowed: absent configuration means an empty collection inventory. Validate configuration before each request and reject malformed, overlapping-unsafe, or unavailable roots without silently broadening scope. Do not accept client-supplied paths as authority. Requests identify a collection and a path relative to its root.

## Operations and policy

Provide exactly these read operations: `documents_collections` (collection names), `documents_list` (bounded relative-path metadata), and `documents_read` (bounded text). Implement corresponding CLI commands with the same validation, limits, and error semantics. Full MCP may invoke them. Read-only and project-management/restricted MCP connections are denied at invocation. Do not make a permission denial reveal whether a collection or document exists. Keep the existing catalog policy consistent with its stable-catalog principle.

## Filesystem safety

Validate canonical roots and open a descriptor for each request, then walk each relative component using directory file descriptors and no-follow semantics. Reject absolute paths, `..`, empty/ambiguous components, symlinks, and traversal outside the selected root. Do not validate a pathname and later reopen it by pathname. Open the final entry relative to its parent descriptor with no-follow, then use `fstat` on that descriptor and accept only a regular file with exactly one hard link. List entries relative to an open directory without following symlinks. Revalidate each file descriptor after reading. Bound directory entries, path lengths, bytes read and work per request. Read no more than the configured maximum plus one byte. Reject oversized input. Decode UTF-8 strictly and reject invalid text rather than replacing bytes.

Block sensitive files using a documented conservative basename/pattern denylist (including credential and private-key names). Deny rather than merely hide names, and test case variants and nested paths. Never follow links to decide whether a blocked file is safe. Return document contents only to authorized callers on successful reads. Never log document contents. Errors are stable, generic, bounded codes/messages that exclude raw exception text, paths beyond safe identifiers, and document bytes.

## Deployment and verification

Compose support is optional and explicit: an operator may bind configured roots into the Core service as read-only. Do not mount them into Broker or Worker. Do not add a Docker socket or other authority. No mount is present by default. Verify inventory parity across full/restricted MCP catalogs as specified by the repository's inventory convention, with restricted calls failing at invocation. Unit and integration tests use temporary directories and hermetic state, never host documents or production. This proposal does not authorize deployment or rollout.
