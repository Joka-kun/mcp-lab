# Integrate reviewed worker profiles

## Why

After #225 (`78746399`), worker integration needs a bounded, auditable path from exact verified patches to queued work. The Beads task is `mcplab-a112a0cb57fbda17`. The change consolidates existing worker capabilities without widening command authority or overstating access.

## What changes

Collect and apply only exact reviewed worker patches. Bound metadata and CPU use, report the actual access profile, make Git failures safe and enqueue atomic. Reduce redundant SQL reads and temporary files, and support recovery as a standalone operation. Specify optional language profiles separately while retaining one canonical MCP surface.

## Scope and safeguards

The change SHALL fail closed on invalid, incomplete, unreviewed, or over-limit inputs. It SHALL add no arbitrary command execution. Verification SHALL use hermetic `unittest` and the native OpenSpec workflow against the exact reviewed tree. CI SHALL qualify the candidate. A confirmed release SHALL preserve the previous image and state for automatic rollback.

## Impact

Worker patch collection, profile metadata, Git integration, queue persistence, recovery, MCP contract documentation, tests, and CI qualification. This proposal does not claim that implementation or tests have passed.
