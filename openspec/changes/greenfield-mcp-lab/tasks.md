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
- [x] Remove machine-specific legacy runtime/migration audit documents from the active product tree.
- [x] Establish the MCP Lab repository, OpenSpec, CI and official upstream documentation as the only project sources of truth.
- [x] Specify MCP Lab as a complete standalone replacement with no legacy runtime, registry, state, secrets or host-global toolchain dependency.
- [x] Move migration-first and machine-specific runtime records out of the active product tree.
- [x] Replace the synthetic SDK grouped-facade probe with tests of the actual MCP Lab Core.
- [x] Replace stale migration-era instructions in the active development, local-agent, tunnel, secrets and recovery guides.
- [x] Add documentation contract tests to prevent retired workflows from returning.
- [x] Pass CI #605 / Secret Scan #960 on commit f2813c8, including all five documentation contract tests.
- [x] Pass CI #609 / Secret Scan #965 after recording the final documentation and OpenSpec status.
- [ ] Prove clean-room installation on a host without any previous MCP/Home Lab system.

## 2. Developer Ecosystem

- [x] Select exact upstream releases and pin Linux amd64/arm64 artifact digests.
- [x] Pin Superpowers to an exact source commit.
- [ ] Implement Developer profile installation and diagnostics from MCP Lab-owned pinned artifacts, without relying on host-global copies.
  - [ ] Build a dedicated Developer OCI image that extends the exact Core runtime.
  - [ ] Verify pinned Beads/OpenSpec/Codebase Memory archive hashes, members and reported versions at image build time.
  - [ ] Include upstream license texts and the component lock manifest in the Developer image.
  - [ ] Add read-only `developer status` and `developer verify` commands.
  - [ ] Add an opt-in Compose Developer service with project-scoped write access and no secrets/Docker socket.
  - [ ] Add an independent Developer image build/smoke-test workflow while keeping Core CI lean.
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
