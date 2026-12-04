# Implementation Tasks

## Minimal MCP Core

- [x] Define one canonical MCP Core and its initial tool surface.
- [x] Implement lab_status and developer_components using the official MCP SDK.
- [x] Validate the candidate component manifest and prevent unverified promotion.
- [x] Add in-process and stdio initialize/tools/list/tool-call tests.
- [x] Obtain passing GitHub CI evidence for the initial implementation commit.

## Bootstrap native Developer Ecosystem

- [ ] Initialize the project-owned Beads workspace and create real task/dependency records.
- [ ] Install Beads 1.3.4 and test create/list/claim/dependency/close plus backup/restore.
- [ ] Install OpenSpec 2.3.0 standalone binary and validate this change.
- [ ] Install Codebase Memory 0.12.1 portable binary, index this exact revision and verify SHA/coverage.
- [ ] Install Superpowers 7.0.2 in a supported agent harness and verify skill discovery.
- [ ] Exercise one end-to-end engineering change using all four components.

## Product lifecycle and access

- [ ] Implement bounded native CLI adapters and workspace scoping.
- [ ] Implement artifact download/checksum/signature verification and side-by-side component activation.
- [ ] Implement doctor/update/backup/restore/rollback.
- [ ] Qualify tunnel-client 0.0.22 and ChatGPT connector routing in an isolated profile.
- [ ] Add safe read-only infrastructure capabilities and separately authorized mutations.
- [ ] Add clean-room amd64/arm64, security, performance and recovery acceptance.
