# Local development workflow

## Why

MCP Lab needs an end-to-end local workflow that produces evidence from real checks on a registered Git project.

## What changes

- Add a CLI workflow with persisted requests, fixed base revisions and bounded attempts.
- Accept a patch from the operator or from an explicitly configured local executable.
- Verify the patch in a separate local Git checkout and return a reusable patch with check results.

## Capabilities

### New capabilities

- `local-development-workflow`: resumable local patch verification and delivery.

### Modified capabilities

None.

## Impact

Adds a CLI module and owner-only state. Reuses the workspace registry, Git and the bounded process runner. GitHub and deployment stay outside this local workflow.
