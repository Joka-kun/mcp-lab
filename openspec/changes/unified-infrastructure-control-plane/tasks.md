# Tasks

## 1. State and registered targets

- [x] 1.1 Add backward-compatible SQLite migrations for infrastructure targets and operation plans, attempts, leases, idempotency and audit events. Schema v7 initializes from fresh state and upgrades v1-v6 fixtures; v7 adds per-target operation grants, rootful-privilege acceptance and resource lock scope. State/orchestrator tests cover backup, restore and recovery, and audit rows reject update/delete.
- [x] 1.2 Add internal target register/list/update/enable/disable APIs with stable IDs, provider/endpoint validation, pinned host-key fingerprints and non-secret credential references; six target-registry tests cover malformed/unknown targets, secret-reference redaction, credential rotation and enable/disable behavior.

## 2. Shared operation and policy pipeline

- [x] 2.1 Add one typed operation catalogue and provider contract with resource scope, risk class, fixed Docker argv builders, finite deadline/output/cancellation metadata; eight tests cover invalid IDs, providers, arguments, injection and the read/change/destructive/critical classes without starting processes.
- [x] 2.2 Add policy evaluation and action-bound prepare/confirm/execute flow for read-only, ordinary, destructive and critical operations; the internal prepare/confirm path persists exact argument digests, requires single-use confirmations for destructive/critical plans, and cancels pending confirmations when target identity or permissions change. Policy evaluation (`evaluate_operation`) and execution (`execute_operation_plan`) now re-check grants, rootful acceptance, recovery plans and stored argument digests in-transaction, fail closed without an adapter, serialize through target/resource leases and record audit events; nine new tests cover missing/stale/replayed/modified confirmations, fail-closed execution, critical recovery requirements and lease serialization. Evidence: 283 tests + 71 subtests passed on the mini-PC (`ssh mini-pc`, pytest full suite) with strict OpenSpec validation passing.
- [x] 2.3 Add durable intent/audit records, target/resource leases, idempotency handling and interruption reconciliation; verify concurrent calls serialize and restart never blindly replays destructive work. Document recovery semantics. `reconcile_interrupted_runs` observes each lease-orphaned run through the adapter's `reconcile` call: an observed effect completes the plan, otherwise it stays interrupted and needs a fresh plan, so destructive work is never auto-replayed. Live-lease runs are left alone. Four reconciliation tests plus the recovery-semantics section in `docs/recovery.md` cover it. Evidence: 293 tests + 71 subtests passed on the mini-PC.
- [x] 2.4 Expose the common target and operation services through the canonical MCP server and CLI without a second registry; verify stdio tool discovery, typed calls and CLI parity. The canonical MCP server now exposes `infrastructure_targets`, `infrastructure_policy` (read) and `infrastructure_plan/confirm/recovery/execute/reconcile` (write, gated by `read_only`), all delegating to the one shared service; the `mcp-lab infra` CLI gains matching `targets/policy/plan/confirm/recover/execute/reconcile` commands calling the same functions. Typed in-process and stdio discovery tests plus CLI parity tests verify it. Evidence: 293 tests + 71 subtests passed on the mini-PC.

## 3. Restricted local and remote execution

- [x] 3.1 Implement the versioned bounded JSON executor protocol and local adapter using fixed argv and the existing process runner; verify limits, error mapping and hostile input rejection. `infrastructure_executor.py` defines version 1 of the strict request/response schema (unknown fields, wrong types, null bytes, oversized payloads, bad JSON and unregistered operations rejected before any process starts) plus `run_request`, which maps timeout/output-limit/non-zero-exit to typed error codes through the shared bounded runner. `infrastructure_local.py` adds `LocalProcessAdapter`, which round-trips each request through the wire protocol, resolves a fixed executable and runs catalogue argv with the operation's deadline and output budget. Twenty-six new tests cover protocol validation, boundary mapping, hostile-argument rejection and an end-to-end plan execution; the full 319-test suite passed on the mini-PC with strict OpenSpec validation passing.
- [x] 3.2 Implement per-target OpenSSH transport with strict pinned host keys, identity-file references, no PTY/forwarding and forced-command host helper; verify key mismatch, unknown protocol, extra command text and transport interruption. `infrastructure_host_helper.py` is the bundled forced-command helper: it reads one versioned JSON request from stdin, validates protocol version/operation/typed arguments, selects fixed argv and writes one versioned JSON response, rejecting extra command text and `SSH_ORIGINAL_COMMAND`. `infrastructure_ssh.py` adds `SshTransport` (strict `StrictHostKeyChecking=yes`, pinned `UserKnownHostsFile`, per-target identity, `-T`, `ClearAllForwardings=yes`, `IdentitiesOnly=yes`, request over stdin via the extended bounded runner) and `RemoteProcessAdapter`, mapping host-key mismatch, transport interruption, timeout and invalid responses to typed codes. `get_credential_ref` exposes the non-secret identity reference. Eighteen new tests cover the helper, endpoint parsing, argv pinning and all four verification cases against a fake ssh; the full 337-test suite passed on the mini-PC with strict OpenSpec validation passing.
- [x] 3.3 Add installation/provisioning and rotation documentation for the non-resident host helper; verify the instructions on a disposable SSH host. `docs/infrastructure.md` documents the non-resident helper, dedicated-key provisioning, forced-command `authorized_keys` options, host-key pinning, target registration, end-to-end verification and identity/host-key rotation. Verified on the mini-PC over SSH: a valid `docker.inventory` request returned real bounded Docker output through the forced command, protocol 99 returned `unsupported_protocol`, extra command text returned `invalid_request`, and a mismatched pinned key failed strict host-key verification; the temporary key entry and wrapper were then removed.

## 4. Docker vertical slice

- [x] 4.1 Complete bounded Docker host/container/image/network/volume inventory, inspect, logs and resource statistics for registered targets; add unit/integration tests and document returned fields and limits. `infrastructure_docker.py` adds `DockerAdapter`, which runs the pinned Docker catalogue through a base executor (local fixed-argv or remote OpenSSH, resolved per target) and parses bounded tab-separated output into typed records: containers/images/networks/volumes lists with counts, single-record inspect and stats, and bounded logs. Lists are capped (512/256/256/256), fields are length- and control-character-checked, and malformed column counts fail closed; lifecycle operations return a bounded outcome. Twelve tests cover parsing, caps, hostile fields and an end-to-end run against a real Docker Engine; returned fields and limits are documented in `docs/infrastructure.md`. The full 349-test suite passed on the mini-PC with strict OpenSpec validation passing.
- [ ] 4.2 Add named container lifecycle, image pull/update/remove, network and volume operations using risk policy and impact previews; test against an isolated Docker Engine including denial and rollback cases.
- [ ] 4.3 Add Docker privilege reporting and rootless preference; verify rootful targets are visibly host-administrator-equivalent and cannot enable changes without explicit target-policy acceptance.
- [ ] 4.4 Bundle pinned Docker CLI and OpenSSH client into the single primary image without socket mounts or a separate Compose profile; verify checksums, image configuration and a clean offline start.

## 5. Docker Compose adapter

- [ ] 5.1 Register Compose projects only by canonical root and validated file set; verify traversal, symlink, external include and arbitrary path rejection.
- [ ] 5.2 Implement config preview, up/down/restart/stop, image refresh and health verification with action confirmation and recoverable rollback; test on an isolated project and document supported Compose features.

## 6. Linux adapter

- [ ] 6.1 Add bounded process, service, filesystem and journal observations through registered hosts; verify pagination, redaction, deadlines and limits.
- [ ] 6.2 Add named allowlisted service changes with risk policy, audit and recovery behavior; test authorization denials and interruption recovery on a disposable host.

## 7. Network adapter

- [ ] 7.1 Add bounded interface, route, DNS and connectivity diagnostics for registered targets; verify no arbitrary host scanning.
- [ ] 7.2 Add network configuration changes only with a tested automatic rollback and explicit critical-operation plan; verify rollback after simulated connection loss.

## 8. Independent qualification

- [ ] 8.1 Run full unit/integration, negative security, concurrency, timeout/cancellation, crash recovery, Docker lifecycle and Compose rollback suites against disposable targets; record exact Git SHA and environment.
- [ ] 8.2 Run strict OpenSpec validation, GitHub CI, Secret Scan and independent security review; resolve all findings and attach evidence to the roadmap.
- [ ] 8.3 After isolated acceptance, perform a separately scoped mini-PC smoke test against disposable resources only; verify installed image digest, executor, host-key behavior, audit and recovery without touching active production services.
- [ ] 8.4 Measure Core image size, idle memory, operation latency and resource ceilings; remove unnecessary runtime/build artifacts only when tests and reproducible-build evidence confirm they are unused.

## Workflow follow-up

- Archive this change only after all implementation tasks and required qualification evidence are complete.
