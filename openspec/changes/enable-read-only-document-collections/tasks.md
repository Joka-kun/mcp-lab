# Tasks: opt-in read-only document collections

- [x] Reconcile worker patches `7645cee1`, `72e6fa53`, and `c3a6fd15` against base tree `483c4251`. Compare overlapping changes, retain compatible work in one candidate, and record any unresolved conflict rather than selecting unsafe behavior.
- [x] Define and validate operator-only collection configuration. Preserve empty defaults and reject implicit/client-controlled roots.
- [x] Implement descriptor-relative, no-follow traversal. Enforce root confinement, regular-file and single-link checks, secret-name blocking, strict UTF-8, byte/list/work bounds, and generic content-free errors/logging.
- [x] Add `documents_collections`, `documents_list`, and `documents_read` to full MCP with restricted-client invocation denial. Add matching CLI operations using shared semantics.
- [x] Update canonical MCP inventory checks so expected names remain consistent across full and restricted catalogs. Test denial behavior separately from catalog visibility.
- [x] Add hermetic tests with temporary roots for empty defaults, traversal, symlink and replacement races, hard links, non-regular entries, secret-name variants, invalid UTF-8, byte limits, redaction, and MCP/CLI parity. Do not inspect host or production documents.
- [x] Add optional Compose Core-only read-only bind mounts for explicit roots. Test absence by default and absence from Broker/Worker.
- [ ] Run applicable validation and independent review on the reconciled candidate. Record results only after execution. Keep this change unrolled-out: no production changes or deployment actions.
