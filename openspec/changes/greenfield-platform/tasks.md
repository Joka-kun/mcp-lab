# Implementation Tasks

## 1. Minimal MCP Core

- [x] 1.1 Define one canonical MCP Core and its initial tool surface.
- [x] 1.2 Implement lab_status and developer_components using the official MCP SDK.
- [x] 1.3 Validate the candidate component manifest and prevent unverified promotion.
- [x] 1.4 Add in-process and stdio initialize/tools/list/tool-call tests.
- [x] 1.5 Obtain passing GitHub CI evidence for the initial implementation commit.
- [x] 1.6 Add the installed mcp-lab CLI for status, components list/install, bootstrap and server run.
- [x] 1.7 Package the canonical component manifest in the wheel and verify the installed CLI works without MCP_LAB_ROOT.
- [x] 1.8 Verify post-bootstrap installed component counts and agent-side Superpowers state through the canonical MCP STDIO endpoint.

## 2. Bootstrap native Developer Ecosystem

- [x] 2.1 Record engineering task ownership. The original issue #148 decision was superseded by the repository-managed Beads registry.
- [x] 2.2 Verify the Beads 1.3.4 amd64 artifact and isolated init/create/dependency/ready/claim/close plus Dolt backup/restore workflow in CI without modifying AGENTS.md.
- [x] 2.3 Verify local embedded-Dolt lifecycle and remote sync in a disposable workspace and execute the arm64 artifact. Beads 1.3.4 passed local file-remote push/bootstrap/pull and backup/restore on the mini-PC; the ARM64 artifact was version-checked under QEMU. Native ARM64 host execution remains a separate qualification requirement.
- [x] 2.4 Verify the OpenSpec 2.3.0 standalone artifact and validate this change with strict mode in CI.
- [x] 2.5 Verify proposal creation, strict validation, spec merging and archive in a disposable OpenSpec project. The registered-workspace smoke test also passed on the mini-PC.
- [x] 2.6 Verify the Codebase Memory 0.12.1 amd64 artifact/version; match the exact workflow Git SHA around a clean synchronous fast index; verify root/head context, metadata_match coverage, graph search, inbound trace_path and native STDIO scout-profile tests in CI.
- [x] 2.7 Verify the signed checksum bundle and arm64 artifact; add incremental reindex and rebuild/recovery tests. Both architecture checksum bundles and the ARM64 binary were verified under QEMU; the offline mini-PC smoke test now covers incremental reindex, stale graph rejection, dirty-index receipt preservation, full rebuild and recovery.
- [x] 2.10 Implement an MCP Lab-owned atomic Codebase Memory receipt bound to an explicit workspace root, exact Git SHA, clean-tree state, installed binary identity and requested metadata_match coverage; add CLI status/fail-closed behavior and a real upstream CI smoke test.
- [x] 2.10.1 Harden receipt, lock and state-directory reads with no-follow descriptors, current-user ownership and exact 0700/0600 modes; validate the complete schema, timestamp, digest and coverage paths; disable repository fsmonitor during Git snapshot capture.
- [x] 2.8 Verify discovery of the pinned Superpowers 7.0.2 skills and exercise verification-before-completion in read-only Codex. The execution log recorded the skill read, command execution and expected independently generated token.
- [x] 2.9 Exercise one end-to-end engineering change using all four components. On an offline, disposable Olympus container, the dirty-checkout Beads bootstrap change passed RED/GREEN against base `e0584585`: Beads created and closed task `mcplab-98j`, OpenSpec validated `greenfield-platform` through the registered workspace, and Codebase Memory 0.12.1 produced a fresh exact-revision receipt and passed the full graph/Scout smoke. The pinned Superpowers brainstorming, TDD, systematic-debugging and verification methods were applied. Fixture commit: `e6efae4afe43388f005c5df1bf6608f9de59c30f`; image: `sha256:0bbe615d648e05cc3fd4ee2baa34159ac846546c674a92c02caf085ee8e3d0b1`.

## 3. Product lifecycle and access

- [x] 3.1 Implement bounded native CLI adapters and workspace scoping. Beads, OpenSpec and Codebase Memory use fixed argument vectors and explicitly registered workspace IDs.
- [x] 3.2 Implement independent component lifecycle using the manifest as trust root: add a trusted multi-version catalog, stage candidates without replacing the active version, run fixed bounded health probes, atomically activate only verified candidates, preserve the previous verified version, and provide confirmed rollback. Current and prior release pins cover both Linux architectures; versioned staging rejects uncatalogued releases. SQLite schema v5 atomically records active/previous versions, health resolves the recorded trusted version, and confirmed activation/rollback APIs and CLI commands are implemented. Focused manifest, installer, migration, activation, rollback and CLI tests pass. Native architecture/compatibility and upgrade-recovery acceptance remains tracked under 3.6.
- [x] 3.3.1 Implement operator-only read-only host diagnostics and qualify a documented backup and rollback.
- [x] 3.3.2 Implement managed update and restore operations. `scripts/compose-update.sh --confirm` builds and rehearses a candidate on a disposable volume, snapshots the existing SQLite state, validates the running Compose service and components, and restores the baseline image and snapshot on failure. The persistent volume is retained; image IDs, backup path and outcome are recorded. Live-engine qualification is tracked under 3.6.
- [x] 3.4.1 Qualify 0.0.22 with the isolated loopback proxy and verify hosted ChatGPT routing on the mini-PC's installed 0.0.20. Both hosted `lab_status` calls succeeded around intentional process loss and automatic systemd recovery. See [qualification results](../../../ROADMAP.md#qualification).
- [x] 3.4.2 Verify hosted ChatGPT routing with the pinned 0.0.22 before and after a managed restart of an isolated mini-PC process. Verify the archive digest and executable version, then uninstall the fixture plugin and remove the test tunnel and runtime.
- [x] 3.5.1 Add bounded host/network diagnostics and Docker inventory through an explicitly configured SSH context without socket access. The host snapshot reports only the observable runtime namespace, cgroup CPU/memory bounds, interface addresses/routes and local MCP Lab state. Docker inventory accepts only an explicit context name whose configured endpoint verifies as SSH, invokes a fixed `docker ps` template through the shared bounded runner, returns a small metadata allowlist, and fails closed without socket fallback. Seven focused infrastructure/CLI tests and strict OpenSpec validation pass; live SSH-context access remains part of platform acceptance. The default isolated Compose image intentionally reports Docker inventory unavailable.
- [x] 3.5.2 Keep the greenfield foundation read-only for infrastructure; the subsequent universal control-plane increment specifies named mutations, shared confirmation policy and audit before exposing any of them.
- [ ] 3.6 Add clean-room amd64/arm64, security, performance and recovery acceptance. The Dockerfile and lock from `e0584585` plus current working-tree source passed offline clean-room amd64 acceptance on the mini-PC; native ARM64, security, performance and recovery cases remain.
- [x] 3.7 Implement the atomic Codebase Memory index receipt and fail-closed CLI freshness status for explicit workspaces.
- [x] 3.8 Enforce the freshness gate on every agent-facing graph call through the canonical Core-level Codebase Memory Scout adapter; search is restricted to exact verified paths and trace is explicitly navigation-only.
- [x] 3.9 Batch exact Codebase Memory coverage checks for indexing and graph freshness into one bounded native call (maximum 128 paths), avoiding per-path subprocess overhead (PR #44).

## 4. Self-hosted product ownership

- [x] 4.1 Record the standalone control-plane boundary and prohibit installed Home Lab runtime/registry dependencies.
- [x] 4.2 Add a source-level regression guard against imports from external Home Lab control-plane modules.
- [x] 4.3 Implement the initial checksum-verified project-local bootstrap path for pinned Beads, OpenSpec and Codebase Memory binaries; signed verification and managed lifecycle remain open.
- [x] 4.4.1 Implement the MCP Lab-owned local workspace registry with explicit registration/listing, canonical paths, duplicate protection and owner-only embedded SQLite state.
- [ ] 4.4.2 Implement profiles, product configuration and independent component lifecycle.
- [ ] 4.5 Validate install, developer workflows, update and recovery on a clean host with no Home Lab installed or reachable.


## 5. Core coverage-response contract

- [x] 5.1 Require exact Codebase Memory path totals, a complete non-paginated response and one-to-one requested/returned path rows; reject duplicate, malformed, missing, unrequested and mismatched rows, with regression tests (current PR stack; hosted verification pending).
