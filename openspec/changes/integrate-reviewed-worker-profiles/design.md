# Design: reviewed worker profile integration

## Baseline

Build on #225 at `78746399` and track Beads `mcplab-a112a0cb57fbda17`. Reuse the existing worker, bounded process, resource, Git, and transactional run-store boundaries. This change specifies integration and qualification, not a new execution authority.

## Decisions

- Treat reviewed patches as immutable inputs. Collect only exact patch content whose identity and review status can be verified. Reject ambiguity, mutation, missing review evidence, and resource-limit violations before enqueue.
- Keep metadata and CPU budgets explicit and bounded. Derive reported access from the effective server launch flags. Invocation guards enforce the permission ceiling.
- Invoke Git only through fixed, bounded operations. Normalize failures into safe errors without exposing credentials or unbounded output. Enqueue all-or-nothing so a failed validation or write cannot leave partial runnable state.
- Reduce repeated SQL reads and temporary-file creation only where transaction and isolation behavior remain unchanged. Recovery SHALL work independently of the original request process and SHALL be safe to repeat.
- Specify optional language profiles separately from the common worker integration. They use operator-approved fixed profiles and do not imply additional commands or access.
- Keep one canonical MCP surface. Do not introduce parallel or compatibility tool surfaces.

## Qualification and rollback

Use hermetic `unittest` with isolated state, native OpenSpec validation, and CI on the exact reviewed tree. Record the tree identity and review evidence with qualification. A confirmed release includes a verified snapshot and automatic rollback if a health check fails. Preserve state and a clear recovery path.
