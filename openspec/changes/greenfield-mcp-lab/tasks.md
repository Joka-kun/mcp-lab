## 1. Architecture and product contracts

- [x] Reassess the repository from first principles.
- [x] Define the greenfield modular-monolith target.
- [x] Define Core, Developer, Infrastructure and Full profiles.
- [x] Define ownership for the four mandatory upstream projects.
- [x] Implement the first read-only MCP Core slice using the official MCP SDK 2.3.0.
  - [x] Add RED contract tests for the two read-only Core tools and real STDIO discovery.
  - [x] Implement the minimal MCPServer factory and STDIO entrypoint.
  - [x] Promote the SDK 2.3.0 runtime hash lock after real protocol verification.
  - [x] Build and smoke-test the runtime image with the new Core.
- [x] Remove migration-only code after usage and dependency verification.

## 2. Developer Ecosystem

- [x] Select exact upstream releases and pin Linux amd64/arm64 artifact digests.
- [x] Pin Superpowers to an exact source commit.
- [ ] Implement Developer profile installation and diagnostics.
- [ ] Implement native Beads task/dependency workflows.
- [ ] Implement OpenSpec proposal/validation/archive workflows.
- [ ] Implement Codebase Memory indexing/query/coverage/revision receipts.
- [ ] Implement Superpowers agent-plugin discovery and onboarding.
- [ ] Add independent upgrade, backup and rollback tests.

## 3. Security and infrastructure

- [x] Define least-privilege and host-helper boundaries.
- [ ] Implement capability authorization and audit evidence.
- [ ] Implement scoped read-only host/Docker/SSH capabilities.
- [ ] Add explicit confirmation and negative security tests for mutations.

## 4. Independent acceptance

- [ ] Clean Linux amd64 installation.
- [ ] MCP STDIO and ChatGPT tunnel end-to-end tests.
- [ ] Developer Ecosystem end-to-end change using all four components.
- [ ] Git revision/index freshness and concurrency tests.
- [ ] Dependency/provenance scans.
- [ ] Performance baselines and rollback rehearsal.
