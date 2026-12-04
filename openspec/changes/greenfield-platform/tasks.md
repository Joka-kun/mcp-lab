# Implementation Tasks

## Bootstrap the native Developer Ecosystem

- [ ] Install and verify Beads v1.3.4 for Linux amd64/arm64.
- [ ] Initialize project-owned Beads state without silently changing global agent configuration.
- [ ] Create the MCP Lab Beads epic and dependency graph; record real task IDs.
- [ ] Install OpenSpec v2.3.0 and validate this change with the native CLI.
- [ ] Install Codebase Memory v0.12.1; scope allowed root/cache and disable optional UI/watchers by default.
- [ ] Index the exact MCP Lab Git revision and record successful index, Git SHA and coverage evidence.
- [ ] Install Superpowers v7.0.2 through a supported agent integration.
- [ ] Verify actual skill discovery and exercise one engineering workflow.

## Implement the Core

- [ ] Define the minimal MCP Core package and tool/capability contracts.
- [ ] Adopt MCP Python SDK 2.3.0 after testing the actual server.
- [ ] Implement bounded native CLI adapters for Beads, OpenSpec and Codebase Memory.
- [ ] Implement configuration, secret isolation, audit and readiness.
- [ ] Integrate the official OpenAI tunnel-client without adding a generic gateway.
- [ ] Verify local MCP stdio and remote SSH stdio.

## Implement infrastructure capabilities

- [ ] Add read-only Linux host diagnostics.
- [ ] Add Docker read-only inventory, statistics and logs through a restricted helper.
- [ ] Add scoped file/project operations and Git workflows.
- [ ] Add SSH host verification and named remote operations.
- [ ] Add separately authorized mutating operations with explicit confirmation.
- [ ] Add hardware/GPU and local-LLM diagnostics.

## Lifecycle and acceptance

- [ ] Implement component install/doctor/update/backup/restore/rollback.
- [ ] Add clean-room amd64 and arm64 installation tests.
- [ ] Add Developer Ecosystem contract and end-to-end tests.
- [ ] Add MCP protocol, security, regression and concurrency tests.
- [ ] Record startup, memory, CPU, tool latency, indexing and image-size baselines.
- [ ] Verify an end-to-end MCP Lab change before archiving this OpenSpec change.
