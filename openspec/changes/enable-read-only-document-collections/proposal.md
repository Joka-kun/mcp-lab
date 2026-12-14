# Proposal: opt-in read-only document collections

## Why

MCP Lab currently has no narrowly scoped way to expose operator-selected reference documents. Add one explicit, read-only capability without widening workspace or host access.

## Scope

Introduce named document collections configured by the operator. Configuration is empty by default. Full MCP clients and the CLI may list collections, list bounded document metadata, and read bounded UTF-8 documents. Restricted MCP clients must be denied these operations. Nothing writes, indexes, or watches collection content. Do not mount anything by default or roll out to production.

## Reconciliation

Prepare one coherent candidate on tree `483c4251` incorporating worker patches `7645cee1`, `72e6fa53`, and `c3a6fd15`. Preserve their compatible intent in a single contract: explicit operator roots, descriptor-based traversal, strict bounded reads, the three-operation MCP surface plus matching CLI operations, and optional Core-only read-only Compose wiring. Restricted profiles lose the read access proposed in the original drafts.

## Acceptance

- Empty configuration exposes no collection content and has no implicit roots.
- Full MCP and CLI have equivalent collection/list/read behavior. Restricted MCP calls are rejected.
- Root confinement, symlink/race resistance, file type/link-count, size, encoding, and secret-file checks fail closed.
- Logs and errors never include document content.
- Optional Compose wiring mounts only explicitly configured roots into Core read-only. Broker and Worker receive no such mount.
- Inventory parity and hermetic security tests are specified. Deployment and rollout are out of scope.
