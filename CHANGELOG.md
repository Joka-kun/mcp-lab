# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.5] - 2026-12-20

### Fixed
- Apply the opt-in native isolation profile to the workflow worker.

## [0.3.4] - 2026-12-20

### Fixed
- Provision private Beads stores on the first authorized task creation.
- Resolve live Codebase Memory installations and private state correctly.
- Inspect Git state through the restricted workspace boundary.
- Return bounded harness-independent workspace context and dispatch candidates through an isolated coordinator.

### Changed
- Record native qualification evidence for the pinned developer components.

## [0.3.3] - 2026-12-20

### Fixed
- Stage verified private Beads snapshots for live reads on nested mounts.
- Report bounded tracked-only Git status when full worktree inspection is unsafe.

## [0.3.2] - 2026-12-20

### Added
- Provide an opt-in Linux container isolation profile for native developer tools.
- Qualify Beads, Git and OpenSpec with a synthetic Compose probe.

## [0.3.1] - 2026-12-20

### Fixed
- Ship the pinned native components and expose verified component health in the Rust image.
- Return consistent workspace context across live harness profiles.
- Preserve committed Broker WAL data in upgrade snapshots and check the candidate before switching.

### Added
- Rust Core now advertises the full 89-tool catalog in every live mode,
  matching Python main; write permissions stay enforced at invocation.
- Added `workflow worker --jobs 0` queue processor (exclusive lock,
  recoverable-run scan, per-cycle capacity, deferred ledger, graceful stop,
  result persistence) and broker staging of validated inputs/patches to Workers.
- Ported Compose lifecycle CLI commands (install/start/stop/restart/logs/uninstall).
- MCP interface 16 adds an optional `dev_queue` view for estimated Worker
  slots by approved test profile. Existing queue views are unchanged.
- MCP interface 15 compares candidate changes against workspace HEAD and can
  explicitly requeue an eligible stale candidate on the original Bead, without
  transferring approval or changing the workspace checkout.

## [0.3.0] - 2026-12-16

### Added
- Interface 14 owner-controlled updates from GitHub main or committed local HEAD,
  with a revision-bound preview, explicit confirmation, durable history and
  software rollback.
- Workspace context and dependency navigation, private session checkpoints,
  cross-chat recovery and independently verified integration of compatible runs.
- Opt-in Node, Rust and mixed-language verification profiles with pinned images.
- Multilingual onboarding in English, Russian, Spanish and Simplified Chinese.
- Release notes generated from the matching changelog entry and a public
  metadata check for machine-specific paths and private addresses.

### Changed
- Redesigned the project overview and consolidated operational and developer
  navigation. Detailed technical reference remains in English.
- Removed installation-specific identities and paths from public configuration
  and documentation. Operator settings remain private.
- Release artifacts include the verified wheel and SHA-256 checksums.

### Security
- Production changes require a separate private owner connection and explicit
  approval. Shared clients do not receive the owner socket.
- The release workflow checks the tag against the package version and uses
  the corresponding changelog section for release notes.

## [0.2.10] - 2026-12-15

### Added
- Stable workspace identity: a move keeps both workspace and project IDs, and
  `workspace repair` (CLI and MCP) reconnects a lost registration to another
  ordinary Git checkout inside the catalog behind a preview digest, verifying
  the commit, remote and evidence before the registry changes.
- Private per-workspace OpenSpec stores keyed by workspace ID: lookup,
  bootstrap, validation, authoring, history and archive resolve by ID, and the
  stored specification revision is verified during repair, backup and review.
- Full native Beads export in one bundle: `backup create --beads-all DIR
  --beads-quiesced` captures every registered workspace with an initialized
  store through `bd backup sync`, enforces each store's configured native
  remote without rewriting it, and `backup restore-beads` stages exactly one
  workspace from the bundle.
- Workspace store migration: `workspace store-migrate|store-rollback|store-status`
  and the matching MCP tools relocate workspace-local `.beads` and `openspec`
  trees into private state behind a preview digest and explicit confirmation.
  Originals are quarantined, never deleted, and rollback restores the recorded
  binding only while both the private copy and the quarantine are unchanged.

### Fixed
- Migration rollback restores the registry binding before removing the private
  copies, so a failed removal cannot leave a private-specs claim with no store.
- `workspace store-status` delegates to the Core container on a container-owned
  state root instead of failing on ownership checks.
- Migration quarantines are excluded from the source copy staged into test
  Workers, keeping embedded databases and specification history off the bounded
  tmpfs.
- Staging removes its scratch copy on any failure and reports non-domain errors
  as migration errors; the Beads ready marker is validated and removed on
  rollback only when the migration created it.

## [0.2.9] - 2026-12-15

### Added
- Unified CI/CD: `scripts/ci/run-checks.sh` is now the single source of check
  procedures for Local, GitHub and Hybrid modes; `scripts/ci/local-cicd.sh`
  drives checks/build/qualify/backup/deploy locally.
- Self-hosting MCP tool `lab_backup` (create/list/verify/restore) plus
  `docs/self-hosting.md` root-cause analysis and conventions.

### Fixed
- Inventory smoke now observes a ready state: CI pins `MCP_LAB_STATE_DIR` to
  the checkout `.state/registry`, avoiding the runner's pre-existing legacy
  state fallback that made the MCP server and the smoke read different paths.

### Changed
- Consolidated the duplicate `encode_request`/`encode_response` bodies in
  `infrastructure_executor.py` into a shared `_encode` helper.

## [0.2.8] - 2026-12-14

### Changed
- The CLI wrapper keeps the pinned runtime in a machine-local directory
  (`${XDG_DATA_HOME:-~/.local/share}/mcp-lab/venv`, overridable via
  `MCP_LAB_VENV`) instead of the checkout's `.venv`, so a shared or
  NFS-mounted checkout no longer leaks one host's absolute-path shebangs
  and interpreter symlink into another host's environment. The runtime is
  recreated whenever its integrity probe fails.

### Fixed
- Broke the runtime import cycle between `infrastructure_operations` and
  `infrastructure_state`: `InfrastructureTarget` is now a `TYPE_CHECKING`-
  only import, so importing the operation catalogue no longer loads the
  state module at runtime.
## [0.2.7] - 2026-12-14

### Added
- Git project lifecycle management. A new Project Manager module
  (`mcp_lab.project_git`) owns bounded inspection, branch/history/remote
  listing, repository validation, two-repository comparison and a two-phase
  merge. The merge computes its result in a disposable scratch repository,
  persists a plan, and applies it as one new uniquely named branch through the
  Host Execution Broker (`workspace.git.merge`), which reuses the hardened Git
  template and the compare-and-swap `update-ref` transaction. Source
  worktrees, indexes and HEADs are never modified; existing branches are never
  overwritten; a HEAD that moved between preview and apply is refused.
- Eight MCP tools (`project_git_inspect`, `project_git_branches`,
  `project_git_history`, `project_git_remotes`, `project_git_validate`,
  `project_git_compare`, `project_git_merge_preview`,
  `project_git_merge_apply`) and a `mcp-lab project git` CLI group.
- MCP tool catalog is now self-announcing: the server advertises
  `tools.listChanged` and pushes `notifications/tools/list_changed` on every
  new session, so a client that cached `tools/list` re-lists instead of keeping
  a stale subset (the 61-vs-53 divergence).
- Safe universal project import and move: `project_import` clones any Git
  repository into the managed catalog preserving history, branches and tags,
  idempotently and without touching the source; `project_move` relocates a
  registered project and re-registers it. Exposed as MCP tools and CLI.

### Fixed
- Process runner separates the stop-phase budget from the leader deadline and
  detects leader exit before the deadline check, so a leader that exits at the
  timeout boundary no longer burns the whole stop budget.
- SSH host-key pinning is bound to the target's host/port record
  (`ssh-keygen -F`) and fails loudly when a pin exists without known_hosts.
- Broker worker lifecycle: cancellation state is restored only for an
  unfinished worker, predecessors are deleted after a successful launch,
  staging happens inside the try block, and consumed results are evicted
  before unconsumed ones.
- `move_project` moves first and rolls the registration back on failure;
  `import_repository` verifies the destination origin for URL sources and
  rolls back when history is lost.
- Orchestrator readiness comment is aligned with `_READY_FILTER`.

## [0.2.6] - 2026-12-12

### Fixed
- `mcp-lab status` no longer crashes on a container-owned state root. The
  Codebase Memory summary called `Path.is_dir`, which re-raises
  `PermissionError` (it only swallows not-found errors); with the state root
  owned by the container identity (65532, mode 2710) the host user could not
  traverse it, so the whole host status failed with exit 2 and no JSON. The
  summary now catches `OSError` and reports Codebase Memory as absent.

## [0.2.5] - 2026-12-12

### Fixed
- `mcp-lab status` inside the Core container reports the runtime view again.
  The layered host view added in 0.2.4 keyed off the state root existing, but
  that root is also mounted inside the container, so the container received
  the host view (Core "unreachable", exit 1) instead of the runtime snapshot.
  `deployment_present` now excludes the container scope, which keeps the
  install readiness probe and the runtime status contract intact.

## [0.2.4] - 2026-12-12

### Added
- One-command backup/restore UX: `mcp-lab backup create` (default
  `<state-root>/backups/<id>`), `backup list`, `backup verify` (newest or by
  ID/path) and top-level `mcp-lab restore <backup-id>`. Restore verifies the
  archive first, checks schema compatibility, saves the current state aside for
  rollback, takes the maintenance barrier, restores registry/runs/Codebase
  Memory and recovers on partial failure.
- Container delegation: when the state root is owned by the container identity,
  the host CLI runs backup/restore/list/verify inside the existing Core
  container (running service or a short-lived process), so operations run as the
  correct owner with no manual chown/chmod, env edits, Compose edits or
  full-stack stop.
- Layered host `status`: host environment, container runtime and developer
  components are reported separately; Core/Broker reachability is probed
  honestly (unreachable, never healthy); `developer_profile_status` is read
  from the live container.
- `doctor` explained findings: each states what was checked, where, why it
  warns, whether it is a real problem and the operator action.

### Changed
- `maintenance_lock` accepts a bounded wait so backup/restore coordinate active
  writes instead of failing immediately.
- `lab_status_snapshot` degrades gracefully when the component inventory
  cannot be read instead of crashing.

### Fixed
- Backup IDs are microsecond-stamped and monotonic; `backup list` is
  newest-first. Restore over existing state no longer requires a manual
  move-aside.

## [0.2.3] - 2026-12-12

### Fixed
- `beads._assert_private_directory`: a setgid state root (the installer
  chmods the state root to 2710) propagates the setgid bit into newly created
  Beads directories, so `registry/beads` and its per-workspace stores ended up
  at mode 0o2700 and failed the owner-only 0o700 check — the first
  `dev_task_create` on a fresh install raised "MCP Lab Beads state directories
  must be owned, real and mode 0700". The directory is now forced back to 0o700
  after creation (and a pre-existing 0o2700 store is repaired), matching the
  setgid handling already used by the broker home and orchestrator run
  directories. Two regression tests cover creation under a setgid parent and
  repair of a pre-existing 0o2700 store. Surfaced by the clean-VM E2E of the
  v0.2.2 release.
## [0.2.2] - 2026-12-12

### Fixed

- `./mcp-lab` wrapper: pin uv to the version required by the lock before
  the first sync. The generic astral installer provides the newest uv,
  which refuses to sync the locked runtime, so a fresh-host install failed
  until uv was manually downgraded. Surfaced by the clean-VM E2E of the
  v0.2.1 release.
## [0.2.1] - 2026-12-12

### Fixed

- `developer_profile_status`: the agent-side Superpowers component no longer
  blocks profile readiness — it counts through its qualification, while a real
  integrity violation (or an integrity state that cannot be verified) still
  prevents the profile from being reported as qualified. Binary and agent-side
  components keep separate counters; `installed` stays false for agent-side by
  design. Regression tests cover every state.
- `compose-update.sh`: the update audit record was passed the state root
  directory instead of `update-history.jsonl`, so every update/rollback raised
  IsADirectoryError and the history file promised by docs/recovery.md was never
  created. Concurrent runs are now serialized by a checkout-local flock; INT
  and TERM exit with 130/143 instead of a possibly-zero status; a broker
  rollback whose health check fails now reports failure instead of success.
- `backup`: `_copy_runs` cleaned the live runs directory before the bundle was
  finalized — a later failure left the state mutated with no backup; the
  cleanup now applies to the copy. `restore_backup` stages and verifies Codebase
  Memory before publishing the state, so a checksum mismatch cannot leave the
  state published without its cbm.
- `broker`: a truncated or non-JSON broker reply raised JSONDecodeError instead
  of BrokerError, crashing the coordinator dispatch cycle.
- `beads`: `_owned_issue` ran the same `bd show` twice per operation.
- `delivery`: candidate export issued two Git subprocesses per file; it now
  uses one batched `ls-files` and one `cat-file --batch` (O(1) subprocesses),
  with the same per-file and aggregate limits.
- `_process`: a child that never drained its stdin could block the runner
  forever on a full pipe; the write is now bounded by the process deadline.
- `deploy`: `.env` upserts are atomic (temp file + rename); the getent probe
  uses the shared bounded process runner.

### Changed

- Declared the direct dependencies `anyio==4.16.0` and `pydantic==2.14.3`
  (previously only transitive via `mcp`).
- Documented `MCP_LAB_DOCKER_CONTEXT(S)` and `MCP_LAB_GIT_SAFE_*` in
  `.env.example` and CONFIGURATION.md.

### Removed

- Dead `scripts/benchmarks/benchmark_worker_scaling.py` (zero references).
- Dead constant `_INTEGRITY_NOT_APPLICABLE` in `artifacts.py`.

### Docs

- `docs/architecture.md`: the schema description now matches the real v8
  schema (11 tables) instead of the initial three-column claim.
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