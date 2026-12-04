## 1. Product and architecture

- [x] Inspect raw repository, manifests, Docker/Compose, CI and tests.
- [x] Review official upstream release metadata, docs and licenses for all four mandatory components.
- [x] Record greenfield product boundary and architecture in ADR 0008.
- [x] Define platform and Developer Ecosystem requirements.
- [ ] Initialize the persistent Beads store and create dependency-linked roadmap tasks.

## 2. Developer Ecosystem qualification

- [ ] Add checksum-pinned Beads, OpenSpec and Codebase Memory binaries to CI.
- [ ] Verify Beads task/dependency/ready/claim/close/doctor workflows.
- [ ] Run OpenSpec init and strict validation in CI.
- [ ] Index MCP Lab with Codebase Memory at an exact commit and verify known symbols.
- [ ] Implement the Codebase Memory revision receipt and stale-query gate.
- [ ] Verify Superpowers v7.0.2 skills and native marketplace manifests.
- [ ] Implement independent install, diagnostics, update, backup, restore and rollback.

## 3. Canonical MCP Core

- [ ] Implement the minimal SDK v2.3.0 server and one tool registry.
- [ ] Add typed capability contracts, per-capability authorization, deadlines, output limits and structured errors.
- [ ] Pass ChatGPT tunnel-client and local STDIO interoperability tests.
- [ ] Add authenticated Streamable HTTP only if a real client requires it.

## 4. Infrastructure capability packs

- [ ] Implement scoped host/hardware read-only diagnostics.
- [ ] Implement SSH enrollment, host-key verification and command allowlists.
- [ ] Implement scoped filesystem and Git operations.
- [ ] Implement Docker read-only access through a restricted boundary.
- [ ] Add explicitly confirmed mutation paths where justified.

## 5. Evidence and release

- [ ] Enforce traceability from OpenSpec requirement to Beads task, commit, tests and CI.
- [ ] Refuse Beads completion without required evidence; add an independent CI gate.
- [ ] Add clean-room install, security, concurrency, update, backup/restore and rollback tests.
- [ ] Record repeatable performance baselines.
- [ ] Remove migration-only code after usage and dependency verification.
