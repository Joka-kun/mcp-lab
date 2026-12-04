# MCP Lab — ROADMAP

**Last updated:** 2026-12-05  
**Product direction:** standalone greenfield replacement platform  
**Canonical status:** this root file is the only current roadmap.

## Source-of-truth policy

- MCP Lab's selected Git commit, OpenSpec specifications, tests, CI evidence and official upstream documentation are authoritative.
- The installed legacy Home Lab is not an architectural, runtime, registry, inventory or qualification authority. No project enrollment or global host installation is a prerequisite for MCP Lab development.
- Beads, OpenSpec, Codebase Memory and Superpowers are components of MCP Lab's own Developer profile. MCP Lab installs and manages them from pinned upstream artifacts; it does not borrow globally installed copies.
- Never claim an upstream workflow is qualified until MCP Lab's own clean-profile integration tests exercise it.
- Do not use the installed legacy system as a runtime test target or acceptance oracle. Clean-room MCP Lab behavior is the acceptance target.

## Latest verified baseline

- Commit `3757df3`: CI #609 ([run 47446029602](https://github.com/Joka-kun/mcp-lab/actions/runs/47446029602)) and Secret Scan #965 ([run 47446029707](https://github.com/Joka-kun/mcp-lab/actions/runs/47446029707)) both passed.
- CI completed in 63 seconds: 123 unit tests (120 passed, 3 skipped), 16 MCP SDK 1.30.0 compatibility STDIO tests, 6 MCP SDK 2.3.0 Core contract tests, manifest/lock checks, dual-architecture wheel checks, OpenSpec validation, runtime-image build, real STDIO discovery and Docker/Compose credential isolation.
- Runtime image: 68,579,446 bytes. Runtime Docker build context: 87.65 kB. All 14 image-contract checks passed; synthetic build-context probes admitted: zero.
- All five documentation contract tests passed, ensuring active development, local-agent, tunnel, secrets and recovery guides do not resurrect retired migration workflows.
- Removing the synthetic SDK grouped-facade/transport probe previously reduced observed CI wall time from 69 to 54 seconds between green runs. This is a measurement of those two runs, not a guaranteed CI duration; hosted-runner variance remains.
- Core uses official MCP Python SDK 2.3.0 and exposes exactly two read-only tools: `health` and `capabilities`.
- Runtime image pins OpenAI tunnel-client 0.0.20. Version 0.0.22 remains a candidate until isolated installation, doctor, STDIO and rollback checks pass.
- The Developer profile installer and end-to-end Beads/OpenSpec/Codebase Memory/Superpowers workflows remain incomplete.

## P0 — Finish the greenfield foundation

- [x] Reassess the product architecture from first principles.
- [x] Select a modular monolith with one canonical MCP Core.
- [x] Define Core, Developer, Infrastructure and Full profiles.
- [x] Assign native ownership to Beads, OpenSpec, Codebase Memory and Superpowers.
- [x] Pin upstream releases, hashes and the Superpowers source commit.
- [x] Add the OpenSpec greenfield change and architecture decisions.
- [x] Implement the first SDK 2.3.0 MCP Core slice with `health` and `capabilities`.
- [x] Verify real Core STDIO discovery in the built runtime image.
- [x] Retire obsolete migration/candidate scripts, tests, Docker targets and CI build paths.
- [x] Remove the Gitleaks binary from product manifests and images while retaining the independent CI Secret Scan.
- [x] Restrict Docker build context to exact files consumed by the runtime image.
- [x] Verify zero synthetic CI probe files enter the image.
- [x] Remove machine-specific legacy runtime/migration audit documents from the active product tree.
- [x] Establish this repository and its own OpenSpec/CI/upstream evidence as the source of truth.
- [x] Remove the synthetic SDK grouped-facade probe; retain real MCP Lab Core contract tests.
- [x] Pass CI #564 / Secret Scan #916 after the probe cleanup.
- [x] Pass CI #581 / Secret Scan #934 after formalizing standalone replacement independence.
- [x] Pass CI #585 / Secret Scan #940 after updating the independent replacement contract.
- [x] Replace stale migration-era instructions in the active development, local-agent, tunnel, secrets and recovery guides.
- [x] Add documentation contract tests to prevent retired workflows from returning.
- [x] Pass CI #605 / Secret Scan #960 on the documentation cleanup and regression tests.
- [x] Pass CI #609 / Secret Scan #965 after recording the final documentation and OpenSpec status.
- [ ] Add profile-based install/config/doctor lifecycle to the operator CLI, bootstrapping from MCP Lab-owned manifests only.
- [ ] Prove the Core installer works on a clean Linux host with no previous MCP/Home Lab runtime, registry, tunnel or global Developer toolchain.
- [ ] Complete clean-room Core installation and ChatGPT tunnel acceptance.

## P1 — Mandatory Developer profile

- [ ] Install Beads from its pinned official artifact; test task create, dependency, ready, claim and close.
- [ ] Install OpenSpec from its pinned standalone binary; test change creation, validation and archive.
- [ ] Install Codebase Memory from its pinned official artifact; test indexing, graph queries, coverage and exact Git-revision freshness.
- [ ] Integrate Superpowers through supported native agent plugin mechanisms.
- [ ] Implement bounded native CLI adapters and per-component diagnostics.
- [ ] Complete one end-to-end MCP Lab change using all four components.
- [ ] Add independent update, backup, restore and rollback tests.
- [ ] Ensure no Developer tool is installed into the Core image.

## P1 — Security and infrastructure

- [ ] Implement default-deny capability authorization and audit records.
- [ ] Implement safe project/file/Git operations with path and symlink protections.
- [ ] Design and qualify the optional narrow host helper.
- [ ] Add read-only host and Docker diagnostics.
- [ ] Add SSH/network diagnostics with strict host-key verification.
- [ ] Add explicit confirmation and negative tests for destructive operations.

## P2 — Product operations

- [ ] Guided installation for Core/Developer/Infrastructure/Full profiles.
- [ ] Readiness, diagnostics and health reporting.
- [ ] Independent component update and rollback.
- [ ] Backup and restore of configuration, secrets references, Beads and OpenSpec state.
- [ ] Clean-room Linux installation on supported architectures.
- [ ] Reproducible builds and provenance verification.

## P2 — Performance and concurrency

- [ ] Establish Core cold-start, warm-start, RSS, CPU and MCP latency baselines.
- [ ] Record Docker build-context bytes and runtime image size in CI.
- [ ] Measure Developer profile download and installed sizes.
- [ ] Measure Codebase Memory indexing time and memory on representative repositories.
- [ ] Test parallel Beads claims and Git worktree isolation.
- [ ] Verify stale-index detection and concurrent source-change rejection.

## Release gates

Nothing is release-complete until it has actual evidence for:

- Clean installation and reproducible build.
- MCP protocol and client connectivity.
- All four native Developer Ecosystem workflows.
- One complete end-to-end engineering change.
- Security and negative authorization/path/secret-isolation tests.
- Backup, restore, update and rollback.
- Performance baselines and concurrency checks.
- Independent review of the security model.

Planned work remains unchecked until verified.
