# Provider-neutral executor adapters

Contract version: `executor/1`  
Generic CLI wire protocol: `elp/1`

This package is the host-internal boundary between MCP Lab's orchestration
engine and an execution runtime. It is not an MCP-callable tool and contains no
provider prompt syntax, hook dialect, transcript format, model name or provider
SDK dependency.

## Adapter contract

`ExecutorAdapter` is a capability-based protocol. `ExecutorRegistry` registers
and resolves an exact `(adapter_id, adapter_version)` pair; it never chooses a
provider implicitly.

| Declaration | Required | Meaning |
|---|---:|---|
| `preflight` | Yes | Check executable/configuration, required capabilities and host-qualified sandbox profile before a run |
| `start` | Yes | Start one attempt with a stable idempotency key and canonical request digest |
| `ordered_events` | Yes | Read strictly ordered, replayable events with an exclusive `after_sequence` cursor |
| `inspect` | Yes | Read the current session snapshot without causing a state transition |
| `interrupt` | Yes | Cooperative stop request with an explicit acknowledgement result |
| `cancel` | Yes | Terminal cancellation; force-stop and reap the process group if the child does not acknowledge |
| `collect_result` | Yes | Return the same immutable terminal result after host-side consistency checks |
| `durable_resume` | Optional | Resume after adapter/host restart only when durable recovery is actually qualified |
| `approval_interaction` | Optional / plan-dependent | Relay a broker decision; the adapter cannot approve or mint a grant |
| `usage_metadata` | Optional | Emit non-authoritative usage/cost telemetry |

`health()` is a mandatory method, not a descriptor capability. It performs a
bounded ELP/1 handshake and shutdown only; it never sends a work request. A
missing optional capability is reported explicitly and cannot be inferred from
an adapter name. The generic local CLI adapter does not declare
`durable_resume` because it has no durable process/session ledger.

The host should create start keys with `make_start_idempotency_key(adapter_id,
run_id, attempt_id, nonce)`. The nonce is stable across retries of one attempt
and changes for a genuinely new attempt. A changed canonical StartRequest digest
for the same key is an idempotency conflict. `reconcile_start` returns `FOUND`,
`NOT_STARTED` only when absence is proven, or `UNKNOWN` when the outcome is
ambiguous; `UNKNOWN` is never a retry signal.

## ELP/1 CLI protocol

The operator config pins an absolute executable, fixed argv prefix, explicit
non-secret environment, protocol/resource budgets and qualified sandbox
profile IDs. The task request cannot choose the executable, append argv, change
cwd or inject environment variables. The process is launched with argv, never
through shell concatenation.

The host and child exchange newline-delimited JSON frames:

1. `hello` - host sends `protocol_version="elp/1"` and a fresh nonce.
2. `ready` - child echoes the nonce and declares its supported feature subset.
3. `start` - host sends the stable idempotency key, request digest, opaque
   session reference and normalized StartRequest. Host-only authorization is
   checked by the adapter but is never serialized to the child.
4. `event` - child sends only the closed normalized event envelope.
5. `interrupt`, `cancel`, `approval_response` and `shutdown` - host control
   frames. Approval response contains only the broker outcome and optional
   operation-result reference.

Child stdout is ELP/1 JSONL only. Stderr is diagnostic data only and is bounded
and redacted. Invalid UTF-8/JSON, unknown frame or event kinds, nonce/version
mismatch, missing/extra identity fields, invalid payloads, oversized frames,
sequence regression, gaps, or any event after terminal fail closed.

The first accepted event is `session_started` at sequence 1. Exactly one
terminal event is allowed: `session_interrupted`, `session_completed`,
`session_failed`, `session_cancelled` or `session_timed_out`. Approval events,
output, progress, usage and diagnostics are nonterminal. A child terminal event
is held from consumers until the host has stopped/reaped the process group.

`session_completed` is successful only when the child event says integer exit
code 0, the actual process exits 0, and the result digest matches the canonical
digest of `{"exit_code": 0, "artifacts": [...]}`. Each artifact contains exactly
`path`, `sha256`, `size_bytes` and `media_type`. A stop acknowledgement must
match its host operation ID; every terminal result is withheld until the host
confirms process-group cleanup. `LOST` / `UNKNOWN` are session/reconciliation
states, not `ExecutorResult` outcomes.

## Event delivery and storage boundary

`events(handle, after_sequence, limit)` treats `after_sequence` as exclusive.
The adapter retains unacknowledged events and replays the same event IDs and
sequences. The consumer advances its next cursor only after #157 commits the
normalized journal event and adapter cursor atomically. Bounded pending storage
applies backpressure; events are never silently dropped. An expired cursor is a
typed error that requires inspection/reconciliation, not a blind jump to latest.

The adapter owns process/session lifecycle and normalized event production. It
does not open SQLite, mutate run projections, schedule work, write GitHub/Git
state, approve actions or create verification evidence. The store owns durable
session/event/cursor persistence; the engine owns retry and pause/escalation
decisions.

## Sandbox and authorization boundary

A write-enabled start requires a non-secret host authorization binding for the
exact RunId, AttemptId, plan/scope digests, worktree/base SHA, executable config
and sandbox profile. Missing, expired or mismatched authorization fails closed.

`CliExecutorAdapter` refuses to start unless a host-provided `ProcessLauncher`
reports the requested sandbox profile qualified. There is deliberately no
unsandboxed production fallback. The launcher receives the complete
`WorktreeContext` (including allowed paths), applies the OS sandbox and path
scope, uses argv with `shell=False`, closes unrelated file descriptors and
creates a dedicated session with process-group ID equal to the child PID. The
adapter independently bounds wall time, stdout/stderr, frame size and
unacknowledged event storage, drains both output pipes, and terminates/reaps the
whole process group on cancel/timeout or protocol failure.

The adapter passes only its configured environment; it rejects common secret,
credential, HOME and SSH-auth environment keys. The child receives no host
permit, approval socket, state database or sibling worktree. OS CPU/memory/PID,
disk and network isolation is the responsibility of the qualified host
sandbox, not child self-report.

## Test adapters

`FakeExecutorAdapter` provides deterministic event IDs/timestamps, scripted
terminal outcomes, idempotent starts, cursor replay and opt-in simulated
`durable_resume`, `approval_interaction` and `usage_metadata`. It has no process,
network, provider or model dependency.

The generic CLI adapter uses a separate long-running session supervisor rather
than changing `mcp_lab._process.run_bounded_process`, which is a one-shot helper
and does not provide persistent sessions, event cursors or control frames.
