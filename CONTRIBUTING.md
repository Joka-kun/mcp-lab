# Contributing

MCP Lab is one product with explicit module boundaries. Changes should strengthen the shared architecture rather than introduce hidden coupling.

## Before changing code

1. Read [architecture](docs/architecture.md), [development](docs/development.md) and the root [roadmap](ROADMAP.md).
2. Check the version and compatibility manifests.
3. Confirm the change does not expose secrets or runtime data.
4. Define expected behavior and tests before implementation.
5. For significant behavior or architecture work, update the active OpenSpec change.

## Pull requests

- Keep changes focused and reviewable.
- Update contracts and documentation when behavior changes.
- Add or update unit, contract and integration tests.
- Pin dependencies and GitHub Actions to immutable versions.
- Include upstream provenance, license metadata and artifact checksums.
- Explain backup, restore and rollback steps for stateful changes.
- Never combine unrelated production upgrades in one change.
- Preserve other agents' commits and worktrees; do not force-push shared branch history.

## Local validation

Use the canonical [development checks](docs/development.md#local-checks).

CI and Secret Scan must pass on the exact commit proposed for merge. Production deployment is a separate, explicitly approved operation.
