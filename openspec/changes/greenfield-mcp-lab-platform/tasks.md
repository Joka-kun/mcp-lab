## 1. Product and architecture

- [x] 1.1 Inspect raw repository, manifests, Docker/Compose, CI and tests.
- [x] 1.2 Review official upstream release metadata, docs and licenses for all four mandatory components.
- [x] 1.3 Record greenfield product boundary and architecture in ADR 0008.
- [x] 1.4 Define platform and Developer Ecosystem requirements.
- [ ] 1.5 Initialize the persistent Beads store and create dependency-linked roadmap tasks.

## 2. Developer Ecosystem qualification

- [ ] 2.1 Add checksum-pinned Beads, OpenSpec and Codebase Memory binaries to CI.
- [ ] 2.2 Verify Beads task/dependency/ready/claim/close/doctor workflows.
- [ ] 2.3 Run OpenSpec init and strict validation in CI.
- [ ] 2.4 Index MCP Lab with Codebase Memory at an exact commit and verify known symbols.
- [ ] 2.5 Implement the Codebase Memory revision receipt and stale-query gate.
- [ ] 2.6 Verify Superpowers v7.0.2 skills and native marketplace manifests.
- [ ] 2.7 Implement independent install, diagnostics, update, backup, restore and rollback.

## 3. Canonical MCP Core

- [ ] 3.1 Implement the minimal SDK v2.3.0 server and one tool registry.
- [ ] 3.2 Add typed capability contracts, per-capability authorization, deadlines, output limits and structured errors.
- [ ] 3.3 Pass ChatGPT tunnel-client and local STDIO interoperability tests.
- [ ] 3.4 Add authenticated Streamable HTTP only if a real client requires it.

## 4. Infrastructure capability packs

- [ ] 4.1 Implement scoped host/hardware read-only diagnostics.
- [ ] 4.2 Implement SSH enrollment, host-key verification and command allowlists.
- [ ] 4.3 Implement scoped filesystem and Git operations.
- [ ] 4.4 Implement Docker read-only access through a restricted boundary.
- [ ] 4.5 Add explicitly confirmed mutation paths where justified.

## 5. Evidence and release

- [ ] 5.1 Enforce traceability from OpenSpec requirement to Beads task, commit, tests and CI.
- [ ] 5.2 Refuse Beads completion without required evidence; add an independent CI gate.
- [ ] 5.3 Add clean-room install, security, concurrency, update, backup/restore and rollback tests.
- [ ] 5.4 Record repeatable performance baselines.
- [ ] 5.5 Remove migration-only code after usage and dependency verification.
