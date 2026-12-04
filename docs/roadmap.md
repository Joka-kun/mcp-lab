# Roadmap

**Last updated:** 2026-12-04 (UTC+03:00)  
**Update rule:** this file is the canonical project status. Every meaningful engineering request updates current status, the next concrete actions and the append-only request log before work is handed back.

## Current implementation snapshot

- Active branch: `feat/replaceable-runtime-local-agents`; PR [#1](https://github.com/Joka-kun/mcp-lab/pull/1) remains Draft.
- The stdio runtime vertical slice, route timeout enforcement, upstream message bounds, backend stream cleanup and least-privilege local-agent CLI are implemented.
- CI run #46 passed all 75 tests and repository checks; secret scan run #116 passed on code commit `c369d60`.
- Local agents currently share the `local-agent` principal. This is a safe default, not per-agent identity authentication.
- Production tunnel, tunnel-client profile, MCP server, systemd units and router configuration remain untouched.

## Product completion criteria

MCP Lab is considered ready for its first stable release only when all of the following are true:

- One-time tunnel onboarding accepts the existing Tunnel ID and Runtime API Key without placing secrets in Git or ChatGPT connector settings.
- ChatGPT connects through one stable tunnel and one stable MCP Lab gateway.
- The gateway exposes stable public tool IDs, schemas and permissions independent of backend implementation.
- A backend can be replaced by changing its target behind the same backend ID, then validating and promoting a new registry snapshot.
- Local MCP agents use the same tool catalogue over stdio and Streamable HTTP, with per-agent principals and default-deny permissions.
- Setup, diagnostics, health, backup, restore and rollback are documented and tested.
- The existing production runtime remains untouched until a separate migration passes all acceptance gates.

## Phase 0 — Repository and safety foundation

- [x] Create the private MCP Lab repository.
- [x] Define one product identity and modular-monolith direction.
- [x] Add pinned CI and secret scanning.
- [x] Add dependency/version and compatibility manifests.
- [x] Record the current production runtime and source-admission constraints.
- [ ] Complete read-only source/runtime inventory and exact admission manifest.

## Phase 1 — SDK-independent contracts

- [x] Immutable public ToolContract metadata.
- [x] Deterministic ToolRegistry with duplicate rejection and startup freeze.
- [x] Exact-match, default-deny PermissionPolicy.
- [x] Stable BackendSpec with stdio argv and Streamable HTTP target validation.
- [x] ToolRoute mapping public contract IDs to backend IDs and upstream tool names.
- [x] BackendRegistry with duplicate protection, route validation, frozen snapshots and backend replacement without changing public contracts.
- [x] Reject non-loopback plain HTTP, embedded URL credentials and secret-shaped environment forwarding.
- [x] Versioned MCP Lab configuration schema and secret-free example.
- [ ] Full JSON Schema invocation validation at the gateway dispatch boundary.
- [ ] Versioned audit-event and health/readiness contracts.

## Phase 2 — Control plane and onboarding

- [x] Strict structural runtime configuration loader: duplicate JSON keys, symlink config files, unsupported fields and oversized files are rejected; the backend registry is frozen after load.
- [x] Minimal CLI entrypoints: `config validate`, `gateway stdio`, `agent serve` and `agent config`.
- [ ] Resolve `env:` and `file:` runtime-key references with owner/mode checks; the loader currently validates and retains the reference but does not read the secret.
- [ ] Secure setup wizard: Tunnel ID + hidden Runtime API Key prompt or existing env/file reference.
- [ ] Secret file creation with owner-only permissions and atomic replacement.
- [ ] Generate a native tunnel-client profile with a secret reference, never a literal key.
- [ ] Run tunnel-client doctor and a read-only MCP handshake before reporting setup success.
- [ ] Operator CLI commands for status, doctor, profile rendering, backend list/validate/switch and safe reload.
- [ ] Trusted principal binding for distinct local agents; do not treat a caller-supplied identity as authentication.

## Phase 3 — Replaceable MCP gateway

- [x] Implement stdio backend client with initialize, paginated tools/list discovery, bounded request timeouts and clean child lifecycle.
- [x] Reconcile configured public routes with discovered upstream tool names and exact input-schema compatibility.
- [x] Implement SDK-independent route dispatch with exact permission checks, basic argument validation and output limits.
- [x] Enforce each public tool's `timeout_seconds` at the backend call boundary.
- [x] Bound upstream stdio messages to 4 MiB, the response queue to 32 messages and discovered catalogues to 10,000 tools; reject invalid JSON constants and unterminated/oversized messages.
- [x] Pass only PATH and explicitly allowlisted non-secret variables to backend processes; terminate a backend after timeout or protocol violation.
- [x] Implement and test the MCP stdio protocol-facing gateway server.
- [ ] Complete JSON Schema validation; the current validator handles only a deliberately limited subset and must not silently accept unsupported constraints.
- [ ] Implement Streamable HTTP backend client with session and disconnect handling.
- [ ] Implement the authenticated MCP gateway endpoint over Streamable HTTP.
- [ ] Implement build-validate-swap configuration reload; preserve last known-good snapshot on failure.
- [ ] Test backend crash, restart, cancellation, duplicate request and partial-response behavior.

## Phase 4 — Local agent interoperability

- [x] Add a local-agent stdio entrypoint and generic MCP client configuration generator.
- [x] Pin `agent serve` to the `local-agent` principal; local-agent CLI arguments cannot select another configured principal.
- [ ] Implement trusted per-agent identity binding and distinct capability profiles. Current local agents share one principal; this is not multi-agent isolation.
- [ ] Ship the authenticated loopback HTTP endpoint.
- [ ] Verify the same public tool catalogue and authorization decisions across ChatGPT and local agents after trusted identity binding exists.
- [ ] Add onboarding examples for different client configuration styles without vendor-specific server code.
- [ ] Add generic CLI/JSON automation for non-MCP clients without duplicating business logic.

## Phase 5 — Source consolidation and feature integration

- [ ] Complete non-destructive source inventory, provenance and license review.
- [ ] Admit the first read-only vertical slice from the existing runtime.
- [ ] Map every imported tool to a public contract, permission and owner.
- [ ] Remove duplicate implementations only after parity tests and rollback evidence.
- [ ] Integrate memory/context and bounded agent orchestration through versioned adapters.
- [ ] Preserve privileged operations as a separate authorization domain.

## Phase 6 — Operations and release qualification

- [ ] Reproducible build and deployment manifests.
- [ ] Health, readiness, structured logs, audit and metrics.
- [ ] Backup and isolated restore rehearsal for every stateful component.
- [ ] Performance baseline at 1, 2, 4 and 8 concurrent clients.
- [ ] End-to-end tests for tunnel, ChatGPT connector, local agents and backend replacement.
- [ ] Tested rollback to the last known-good gateway, backend and configuration snapshot.
- [ ] First qualified release; production promotion remains a separate explicit action.

## Acceptance gates

A feature is not marked complete because its documentation or interface exists. It requires:

1. unit tests for valid and invalid inputs;
2. contract tests against the real protocol boundary;
3. security negative tests, including secret isolation and default-deny behavior;
4. integration tests against an isolated backend;
5. evidence bound to the exact commit and dependency lock;
6. recovery/rollback evidence where state or live services are involved.

## Per-request engineering log

| Date | Request / increment | Result | Production impact |
|---|---|---|---|
| 2026-12-04 | Initial repository foundation | Private repository, CI, secret scan, version manifests and SDK-independent tool/policy core | None |
| 2026-12-04 | Replaceable server and local-agent architecture | Added backend identity, public route contracts, registry, transport/security validation, config schema, ADRs and setup/agent documentation | None |
| 2026-12-04 | First gateway dispatch slice | Added stdio MCP client, paginated tool discovery, strict route/schema reconciliation, default-deny dispatch, output budgets and backend environment isolation. The suite ran 59 tests at commit 9dd8c172445d6f74e6b85ea84cb03e6b15a3d596bed26e94b74feffdfe90b956. | None |
| 2026-12-04 | Runtime audit and hardening | Enforced per-tool timeouts; bounded upstream stdio messages (4 MiB), response queue (32) and tool catalogue (10,000); rejected non-standard JSON constants; pinned local-agent CLI to the least-privileged principal. Added timeout and oversized-message tests. CI #43 and secret scan #110 passed on code commit 670abf0. Documentation reconciled with the actual implementation; PR #1 remains Draft. | None |
| 2026-12-04 | Backend stream lifecycle cleanup | Close child stdout after process shutdown and assert stdin/stdout handles are closed. CI #46 passed 75 tests, compileall, YAML and diff checks with no ResourceWarning; secret scan #116 passed on commit c369d60. | None |

For every subsequent user request, append a dated row describing what changed, what was tested, the branch/PR or commit, and whether production was touched. Keep this roadmap synchronized with actual repository state; do not mark a gate complete without evidence.
