# Implementation Tasks

## 1. Minimal MCP Core

- [x] 1.1 Define one canonical MCP Core and its initial tool surface.
- [x] 1.2 Implement lab_status and developer_components using the official MCP SDK.
- [x] 1.3 Validate the candidate component manifest and prevent unverified promotion.
- [x] 1.4 Add in-process and stdio initialize/tools/list/tool-call tests.
- [x] 1.5 Obtain passing GitHub CI evidence for the initial implementation commit.
- [x] 1.6 Add the installed mcp-lab CLI for status, components list and server run; verify the entry point and real STDIO startup path.
- [x] 1.7 Package the canonical component manifest in the wheel and verify the installed CLI works without MCP_LAB_ROOT.
- [x] 1.8 Verify post-bootstrap installed component counts and agent-side Superpowers state through the canonical MCP STDIO endpoint.

## 2. Bootstrap native Developer Ecosystem

- [ ] 2.1 Initialize the project-owned Beads workspace and create real task/dependency records.
- [x] 2.2 Verify the Beads 1.3.4 amd64 artifact and isolated init/create/dependency/ready/claim/close plus Dolt backup/restore workflow in CI without modifying AGENTS.md.
- [ ] 2.3 Initialize the canonical Beads workspace, verify Dolt remote push/pull and execute the arm64 artifact.
- [x] 2.4 Verify the OpenSpec 2.3.0 standalone artifact and validate this change with strict mode in CI.
- [ ] 2.5 Exercise the OpenSpec proposal/validate/archive lifecycle in an isolated project copy.
- [x] 2.6 Verify the Codebase Memory 0.12.1 amd64 artifact/version; match the exact workflow Git SHA around a clean synchronous fast index; verify root/head context, metadata_match coverage, graph search, inbound trace_path and native STDIO scout-profile tests in CI.
- [ ] 2.7 Verify the signed checksum bundle and arm64 artifact; add incremental reindex and rebuild/recovery tests.
- [x] 2.10 Implement an MCP Lab-owned atomic Codebase Memory receipt bound to an explicit workspace root, exact Git SHA, clean-tree state, installed binary identity and requested metadata_match coverage; add CLI status/fail-closed behavior and a real upstream CI smoke test.
- [ ] 2.8 Install Superpowers 7.0.2 in a supported agent harness and verify skill discovery.
- [ ] 2.9 Exercise one end-to-end engineering change using all four components.

## 3. Product lifecycle and access

- [ ] 3.1 Implement bounded native CLI adapters and workspace scoping.
- [ ] 3.2 Implement artifact download/checksum/signature verification and side-by-side component activation.
- [ ] 3.3 Implement doctor/update/backup/restore/rollback.
- [ ] 3.4 Qualify tunnel-client 0.0.22 and ChatGPT connector routing in an isolated profile.
- [ ] 3.5 Add safe read-only infrastructure capabilities and separately authorized mutations.
- [ ] 3.6 Add clean-room amd64/arm64, security, performance and recovery acceptance.
- [x] 3.7 Implement the atomic Codebase Memory index receipt and fail-closed CLI freshness status for explicit workspaces.
- [ ] 3.8 Enforce the freshness gate on every agent-facing graph call through the eventual Core-level Codebase Memory adapter/proxy.

## 4. Self-hosted product ownership

- [x] 4.1 Record the standalone control-plane boundary and prohibit installed Home Lab runtime/registry dependencies.
- [x] 4.2 Add and pass a source-level regression guard against imports from external Home Lab control-plane modules.
- [ ] 4.3 Implement project-owned bootstrap for the pinned Beads, OpenSpec and Codebase Memory binaries with checksum/signature verification.
- [ ] 4.4 Implement MCP Lab-owned workspace selection, profile/configuration and component lifecycle without an external project registry.
- [ ] 4.5 Validate install, developer workflows, update and recovery on a clean host with no Home Lab installed or reachable.

## 5. Project-local candidate artifact installation

- [x] 5.1 Add CLI commands to list pinned components, install one candidate and bootstrap the Developer profile.
- [x] 5.2 Verify exact archive size and SHA-256; safely extract only an allowlisted regular-file executable and write an atomic versioned install receipt under `.state/components/`.
- [ ] 5.3 Verify upstream signed checksum bundles and native ARM64 execution before any component is activated.
- [ ] 5.4 Add doctor, explicit activation, update and rollback lifecycle with clean-room recovery tests.
