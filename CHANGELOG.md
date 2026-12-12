# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

## [Unreleased]

## [0.2.0] - 2026-12-12
- `./mcp-lab` root wrapper: materialises the pinned uv runtime and delegates
  to the CLI; the single entry point for installation and operation.
- CLI lifecycle commands: `install`, `start`, `stop`, `restart`, `update`,
  `logs`, `uninstall` (module `mcp_lab.deploy`, 13 unit tests).
- Generic `broker` service in `compose.yaml`: same immutable image as Core,
  state-root bind at an identical host/container path, Docker socket group and
  staging GID via `MCP_LAB_DOCKER_GID` / `MCP_LAB_STATE_GID`. A clean checkout
  now runs Core + Broker from one Compose project.
- `.env.example` documenting every deployment variable.
- `MCP_LAB_STATE_GID`: the Broker joins the state root's group, so installation
  works with or without root (container identity 65532 or the invoking group).
- Documentation set: QUICKSTART, INSTALL (platform matrix), CONFIGURATION,
  UPGRADE, BACKUP_RESTORE, TROUBLESHOOTING; LICENSE (MIT); this changelog.
- Release workflow (`.github/workflows/release.yml`) on `v*` tags: locked
  build, component pin validation, full test suite, wheel + SHA256SUMS.

### Changed

- Tests are hermetic: `HermeticStateMixin` gives every test a fresh 0700
  `MCP_LAB_STATE_DIR`, removing the 12 environment errors caused by the
  checkout `.state` mode on developer machines.
- `compose.yaml` state volume replaced by the host state-root bind required by
  Worker bind sources resolved by the Docker daemon.

## [0.1.0]

### Added

- MCP Core over stdio (MCP Interface v9, 53 tools) with full, read-only and
  project-management connection profiles.
- Host Execution Broker sidecar: UDS + SO_PEERCRED, rootless Docker socket,
  image allowlist, resource admission, isolated Docker Workers, independent
  reviewer, confirmed local/GitHub publication with receipts.
- Native developer ecosystem pinned by checksum: Beads 1.3.4, OpenSpec 2.3.0,
  Codebase Memory 0.12.1, Superpowers 7.0.2 (agent-side).
- Workspace registry, project connections (local/GitHub/hybrid), bounded
  OpenSpec lifecycle, freshness-gated Codebase Memory Scout adapter.
- Backup/verify/restore of the state root; Compose update with rehearsal and
  automatic rollback.
- CI: locked build, wheel + manifest validation, component pins, unit/MCP
  integration tests, Beads/OpenSpec/CBM smoke tests, performance benchmark.