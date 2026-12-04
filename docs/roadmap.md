# MCP Lab — ROADMAP

**Direction:** Greenfield self-hosted AI Developer and Infrastructure Platform.  
**Updated:** 2026-12-04.  
**Architecture:** Proposed in [docs/architecture.md](architecture.md) and [ADR 0008](adr/0008-greenfield-platform-architecture.md).

## Current state

The repository is not yet the new MCP Lab product.

- PR #2 remains Draft/open and implements a Docker-first legacy-runtime migration scaffold.
- runtime/server.py is absent. There is no working Greenfield MCP server in the repository.
- Beads, OpenSpec, Codebase Memory and Superpowers are not yet integrated as product components.
- The current docs and scripts still contain legacy source-admission, candidate and 41/42-tool acceptance work.
- CI #431 and Secret scan #782 passed on the current PR head. CI #429 recorded 168 unit tests, 16 pinned SDK v1 stdio tests, a synthetic SDK v2 compatibility probe, Docker builds and migration/security checks. These are scaffold checks, not Greenfield product acceptance.
- No production tunnel, host service or Home Lab deployment was changed by this reassessment.

## Product decisions

1. Build MCP Lab as a new product; do not import the old runtime as a prerequisite.
2. Beads, OpenSpec, Codebase Memory and Superpowers are mandatory first-class product components.
3. Preserve their native responsibilities and data stores.
4. Use the official OpenAI tunnel-client; do not implement a custom tunnel.
5. Keep the Core small. Use native upstream MCP servers, CLIs and agent skills according to their actual integration type.
6. Do not create a generic MCP gateway unless a tested ChatGPT/client limitation makes a narrow composition adapter necessary.
7. Use Docker Compose for self-hosted deployment; no mandatory Kubernetes, Redis, Postgres or web dashboard.
8. SSH is the first remote-host boundary. Host/root/Docker mutations remain disabled until a separately reviewed operation boundary exists.
9. Do not automatically import or register old projects.
10. Keep documentation and this roadmap aligned with verified implementation, not plans.

## Priority roadmap

### P0 — Architecture and product definition

**Status: completed for review; proposed for implementation.**

- [x] Inspect the current repository, PR, source tree, Dockerfile, Compose topology, CLI, architecture and roadmap.
- [x] Identify the mismatch between the migration scaffold and the intended Greenfield product.
- [x] Define the mandatory Developer Ecosystem and its native integration types.
- [x] Define the target architecture, security boundary and first product profiles.
- [ ] Obtain operator approval of ADR 0008 before implementation decisions become accepted.

### P1 — Minimal working MCP Core

**Status: not started.**

- [ ] Create a real first-party MCP server using the official stable MCP SDK and public APIs.
- [ ] Implement a minimal, honest tool surface: health, capability status, explicit workspace selection and safe first-party diagnostics.
- [ ] Implement one configuration format and one project-local state contract.
- [ ] Keep registration in the actual server; do not add a disconnected generic registry.
- [ ] Implement end-to-end initialize, tools/list, schema validation and tool-call tests.
- [ ] Run the server through stdio and verify it independently of the OpenAI tunnel.

**Exit criteria:** a clean Linux install starts a real MCP server and an MCP client can invoke at least one real, safe first-party tool.

### P2 — Mandatory Developer Ecosystem

**Status: not started.**

- [ ] Beads: pin and install the native CLI; initialize MCP Lab's own task store; test create, dependency, ready, claim and close. Use beads-mcp only where MCP-only access requires it.
- [ ] OpenSpec: pin the CLI and Node runtime; initialize MCP Lab specifications; test proposal, validation, apply evidence and archive.
- [ ] Codebase Memory: install a verified upstream binary; index MCP Lab; test structural queries, impact analysis and revision freshness.
- [ ] Superpowers: install through the supported agent plugin/skill mechanism; verify skill discovery and at least one engineering workflow in Codex.
- [ ] Add independent health, version, update and rollback checks for each component.
- [ ] Ensure each upstream remains the authority for its own data.

**Exit criteria:** all four components pass real workflow tests and MCP Lab itself uses them.

### P3 — Unified client access

**Status: research and qualification required.**

- [ ] Qualify the exact OpenAI tunnel-client release intended for the product.
- [ ] Test multi-channel stdio bindings with the required main channel.
- [ ] Verify which channel-routing behavior is actually available to ChatGPT connectors.
- [ ] Configure local agents to connect directly to native MCP servers where practical.
- [ ] Decide whether a narrow single-endpoint composition adapter is required.
- [ ] Test restart, child failure, timeout and session behavior.

**Exit criteria:** ChatGPT and local agents can reliably reach the intended capabilities without duplicate tunnel processes or an unnecessary gateway.

### P4 — Infrastructure profile

**Status: not started.**

- [ ] Add read-only host diagnostics.
- [ ] Add SSH-based remote diagnostics with explicit host identity and workspace boundaries.
- [ ] Add Docker inventory through a reviewed read-only boundary or remote Docker context.
- [ ] Add scoped file/project operations.
- [ ] Define prepare/confirm/apply for any mutating operation.
- [ ] Keep raw Docker socket, unrestricted shell, sudo and arbitrary scripts out of Core.

**Exit criteria:** each infrastructure capability has a tested execution boundary, permissions and failure behavior.

### P5 — Product installation and lifecycle

**Status: partial legacy scaffolding exists; target design not implemented.**

- [ ] Replace migration-oriented setup with a guided project-local install.
- [ ] Implement profile selection and capability diagnostics.
- [ ] Simplify the host launcher to checkout resolution and scoped Compose operations.
- [ ] Remove migration-only image targets and commands after the Greenfield runtime replaces them.
- [ ] Implement component update, backup, restore and rollback.
- [ ] Verify clean installation on a second independent Linux environment.

**Exit criteria:** a new operator can install and operate MCP Lab without access to the developer's machine or credentials.

### P6 — Reliability, security and performance

**Status: not started for the Greenfield product.**

- [ ] Threat model and least-privilege review.
- [ ] Workspace escape, symlink, secret and process-boundary tests.
- [ ] Upstream version and provenance checks.
- [ ] MCP contract and real tool integration tests.
- [ ] Multi-agent concurrency tests where the selected workflows support concurrency.
- [ ] Startup, memory, CPU and tool-latency benchmarks.
- [ ] Tunnel deadline and large-payload behavior.
- [ ] Update/rollback and backup/restore drills.

**Exit criteria:** reproducible acceptance evidence exists for the product, not just for its Docker scaffold.

## Legacy work disposition

The following are no longer Greenfield release gates:

- 38 legacy registrars.
- The 41/42 legacy tool catalogue.
- 55/56 source/deployment parity.
- Recovery of the old Compose adapter Git blob.
- Importing the old Home Lab runtime and its owner-specific project registrations.

Keep the old migration scripts, inventory and evidence available as historical reference until the new product has replaced them. Do not spend more engineering effort completing the old import pipeline unless a specific required capability cannot be recovered in any simpler way.

## Immediate next actions

1. Review and approve or amend ADR 0008.
2. Create the first OpenSpec change for the minimal MCP Core.
3. Create Beads tasks for the Core and four upstream integrations.
4. Add Codebase Memory indexing for the current MCP Lab source.
5. Install Superpowers in the selected coding-agent harness.
6. Implement and test the first real MCP server before expanding infrastructure capabilities.
