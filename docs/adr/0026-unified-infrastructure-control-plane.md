# ADR 0026: Unified infrastructure control plane

- **Status:** Proposed
- **Date:** 2026-12-06 (numbered 0026; originally drafted as 0023, which was already taken by the artifact inventory hot-path record)

## Context

MCP Lab needs one control surface for registered local and remote infrastructure. The first implementation adds read-only host/network snapshots and Docker inventory, but not target lifecycle, policy, action-bound confirmation, durable audit or crash recovery. The product must stay local-first and must not depend on Home Lab.

Rootful Docker access is effectively host-administrator authority: Docker can start a container with host paths mounted and alter the host. A transport choice such as SSH does not reduce this authority.

## Decision

- Keep one MCP Core, one primary Compose deployment, one canonical MCP tool registry, and the existing SQLite state store. Do not create a second admin app, daemon, database or deployment profile.
- Add one internal typed infrastructure operation service and provider adapters. Register targets explicitly by stable ID; never discover hosts automatically. Reuse it from MCP and CLI entry points.
- Keep fixed operation IDs and structured argument builders. Never expose a shell or generic Docker Engine API tool.
- Use OpenSSH with strict host-key checking and per-target credentials for remote Linux execution. A dedicated host helper runs as an SSH forced command, validates a versioned bounded JSON protocol, and invokes fixed executables. It is not a resident daemon. Reject PTY, forwarding, unexpected commands and unknown operations.
- Do not mount Docker socket into Core and do not use a Docker SSH context as the authorization boundary: it gives the caller the daemon account's full API authority. Do not initially deploy Docker authorization plugins; their daemon-specific configuration and incomplete coverage of some streaming/hijacked operations make them a poor first policy boundary.
- Prefer rootless Docker targets. Mark rootful Docker targets as host-administrator-equivalent and require operator acceptance of that privilege before enabling changes.
- Use one-time plans and SQLite operation records, idempotency keys and target/resource leases. Confirmations bind to the exact target and canonical argument digest; a restart never silently replays an ambiguous destructive action.
- Implement the Docker adapter first, then Compose, Linux and network adapters in gated increments. Keep each adapter's tests and docs with that increment.
- Preserve the current read-only MCP diagnostics/inventory until the new operation path is qualified. No production service, router or active deployment-host project is changed by this decision.

## Alternatives considered

### Raw local Docker socket

Rejected for Core: it exposes the complete Engine API, and a rootful daemon can be used to modify host filesystems.

### Docker CLI over a Docker SSH context

Rejected as an authorization layer: it protects transport with SSH but forwards the Engine API and does not constrain the CLI to the MCP Lab operation allowlist.

### Docker Engine authorization plugin

Deferred: it could enforce API-level policy on a configured daemon, but brings daemon lifecycle/configuration changes and has edge cases around API coverage, hijacked and streamed requests. It is not required for the initial named-operation contract.

### A persistent remote agent or gateway

Rejected: it adds a service and lifecycle to secure. A forced-command executable provides a smaller transport boundary while keeping execution on the target.

### Generic SSH shell executor

Rejected: command strings are difficult to validate, audit, scope and safely retry. The typed protocol is explicit and testable.

## Consequences

- Host-side installation of the small restricted executor and SSH key provisioning are required for remote targets.
- A compromised executor still has the operating-system account's privileges; rootless Docker reduces, but does not erase, that trust.
- SQLite owns operation attempts, leases, plans and receipts. Target configuration is explicit and owner-only; credentials remain files referenced by ID, never database values.
- The live Beads database and deployment-host shell/Compose state are not available in the current environment. OpenSpec status can be tracked, but the Beads seed is not substituted for its live state and deployment is not claimed verified.

## Verification

Strict OpenSpec validation; unit tests for policy, plans, audit, leases, SSH validation and argument builders; integration tests on an isolated Docker Engine and SSH host; negative tests for unknown targets, host-key mismatch, arbitrary command input, replay and over-limit output; crash/concurrency/recovery tests; CI, Secret Scan and independent security review. A deployment-host smoke test uses only disposable resources after the isolated acceptance passes.
