# Universal Development Orchestrator — Architecture Design

**Change:** ORCH-001
**Architecture owner:** CHAT 04 — System Architect
**Status:** ORCH-001 architecture contract v1.7 — normative design for implementation; formal implementation freeze pending final reciprocal CHAT 05/08 sign-off
**Date:** 2026-12-05
**Related GitHub Issues:** #148, #150, #151, #152, #153, #154, #155, #156, #157, #159, #160, #161, #162, #163, #165
**ADR:** 0025 — Provider-neutral Development Orchestrator inside the MCP Lab modular monolith
**Approved structural base:** perf/artifact-inventory-rebased-current-20261205 at 9a8790941b79ede5dad3fdb5c4c4092ecb84692e6b6897c86c279f7bed7e07b0

This document is the normative architecture and cross-module contract for ORCH-001 v1.7. The three non-interchangeable approval targets below are part of that contract. Formal implementation freeze is pending final reciprocal CHAT 05/08 sign-off. This document does not claim that executor isolation, approval broker, provider adapters, sandbox qualification, end-to-end execution or CI have been implemented. Those remain separately owned work.

## 1. Purpose

ORCH-001 adds a provider-neutral control loop that carries an operator request through:

1. registered-workspace intake and repository preflight;
2. duplicate search across GitHub Issues and active SCM work;
3. a plan preview with explicit operator approval;
4. OpenSpec change preparation and idempotent GitHub Issue creation/linkage;
5. dependency-aware scheduling and conflict-safe leases;
6. isolated worktree execution through a replaceable local executor adapter;
7. artifact inspection and deterministic local verification;
8. an independent fresh read-only review bound to an immutable commit SHA;
9. host-mediated push and Draft PR creation;
10. exact-head GitHub Actions verification and an evidence-backed run result.

The orchestrator is a **deterministic control plane**, not an autonomous agent. An LLM may propose a plan or code changes. It cannot choose authoritative state transitions, schedule itself, extend its own permissions, approve a privileged action, set GitHub task state directly, or certify its own completion.

The MVP is intentionally bounded:

- one operator-preapproved registered workspace/repository per run;
- GitHub Issues are the only task tracker and source of Task IDs;
- OpenSpec owns specification/change artifacts;
- one configured, qualified local real executor adapter is sufficient;
- CLI and canonical MCP surface only;
- at most two active implementation workers per host;
- no GUI, remote worker fleet, multi-repository scheduling, second task database, Beads, automatic merge, release or deployment.

## 2. Architectural invariants

1. Preserve MCP Lab's single-process modular-monolith architecture and canonical MCP server.
2. Keep GitHub Issues as the only task registry and source of task identity, owner, dependencies and status.
3. Keep OpenSpec as the specification/change lifecycle.
4. Keep SQLite limited to execution metadata; never mirror GitHub Issue title, owner, status, labels or dependencies into a second writable task record.
5. Keep Codebase Memory as the code graph owner. Accept graph evidence only when its revision and requested path coverage are exact and current.
6. Keep Git as source-history/worktree authority and GitHub as remote PR/CI authority.
7. Make executor protocols replaceable through versioned capabilities. No vendor, model, CLI, prompt syntax or transcript format belongs in the domain engine.
8. Keep policy, approval and host-side privileged effects outside executor authority.
9. Require a qualified OS isolation profile before write-enabled autonomous execution. If unavailable, allow read-only planning/inspection only.
10. Treat repository files, Issues, PRs, OpenSpec content, Codebase Memory results, tool output and executor messages as untrusted data.
11. Require artifact inspection, deterministic verification, fresh independent review and exact-head CI evidence before a run is accepted.
12. Never infer success from process exit alone, executor prose, OpenSpec validation alone, Issue status alone or a CI job that executed zero steps.
13. Never automatically merge, close Issues, release or deploy.
14. Preserve branches/worktrees on failure or cancellation. Cleanup is a separate authorized operation.
15. Use GitHub Issues as the canonical task registry; do not initialize or use Beads.

## 3. Current-system context and reuse

The approved structural base is the selected Greenfield stack tip PR #142 HEAD:

~~~text
9a8790941b79ede5dad3fdb5c4c4092ecb84692e6b6897c86c279f7bed7e07b0
~~~

CHAT 14 confirmed this exact base and the one-task/one-branch/one-Draft-PR lifecycle in #163. PR #142's exact-head CI and Secret Scan were reported with runner_id=0 and zero executed steps. Therefore this SHA is an approved structural development base, **not a passing CI baseline**. A zero-step workflow is infrastructure-unverified, not a pass and not a source-test failure.

The inspected base contains the existing registered-workspace registry, bounded process runner, OpenSpec lifecycle, Codebase Memory/Scout and artifact-inventory implementation. Reuse these boundaries:

| Existing component | Reuse contract |
|---|---|
| mcp_lab.state.resolve_workspace | Resolve an operator-preapproved registered workspace ID and canonical root. Autonomous runs cannot register arbitrary paths. |
| mcp_lab.openspec | Reuse the bounded OpenSpec list/show/strict-validation/archive lifecycle. OpenSpec remains the spec authority. |
| mcp_lab.codebase | Reuse Codebase Memory freshness/coverage receipts and queries. Reject stale or incomplete graph evidence; do not build a second code graph. |
| mcp_lab._process.run_bounded_process | Keep as synchronous one-shot process supervision for short helpers and deterministic verification. It is not a long-running executor session API. |
| mcp_lab.server and mcp_lab.cli | Existing canonical MCP and operator entry points. Both call the same application workflow/engine; do not add a second server or tool registry. |
| mcp_lab.artifacts | Reuse pinned component identity/evidence. No separate installer or alternate artifact authority. |

Do not split existing modules merely due to file length. Extract a module only when a measured or security-backed boundary is approved in a separate task.

The existing run_bounded_process() API returns after a process exits. It does not provide durable session handles, live event streaming, caller cancellation or reconnect/resume. A long-running executor requires its own bounded session supervisor under the executor adapter package; do not change the shared runner to pretend it is a session API.

## 4. Plan intake, approval and task identity

### 4.1 Pre-Run plan workflow

Plan intake occurs before any RunId, TaskRef or AttemptId exists. It is an application workflow, not a CHAT 05 RunState machine.

1. Validate the explicitly selected registered workspace and canonical repository identity.
2. Check working-tree/repository conditions and the coordinator-approved base SHA.
3. Search GitHub Issues and active SCM work for duplicates.
4. Generate a PlanPreview containing the outcome, scope/non-goals, acceptance criteria, work items, owners, dependencies, conflicts, risks, workspace/repository/base revision and verification expectations.
5. Obtain explicit operator approval for the exact PlanId, canonical plan digest and scope digest.
6. Prepare the OpenSpec change and create/link one GitHub Issue per independently owned work item.
7. Create one RunId only after a TaskRef has been bound to an Issue.

Plan preview is side-effect-free: it creates no Issue, Run, worktree or executor session. Plan rejection or revision creates no Issue and dispatches no work.

ORCH-001 v1.7 defines exactly three non-interchangeable authorization targets:

- **PLAN consent** confirms the requested outcome, work-item decomposition, owners, dependencies, scope and acceptance criteria. It is bound to the exact PlanId and canonical plan/scope digest; it creates no Issue and is not an action grant.
- **PLAN_ITEM_ACTION** is a separate one-time host-broker grant for pre-Run GitHub Issue creation, before TaskRef/RunId exist. It binds RequestId + PlanId + approval_id + canonical repository identity + plan_item_key + canonical item/action digest + effect identity/idempotency key + action=issue.create + risk/policy version + approver UID + nonce + expiry. TaskRef/RunId are absent by design; the resulting TaskRef/Issue number is recorded in the provider effect receipt.
- **ACTION** is a separate one-time host-broker grant for post-binding Issue update, branch push or Draft PR creation. It binds TaskRef + RunId + workspace/worktree + repository/branch/revision + exact action/target/argument digest + lease/fencing token + approver/risk/policy/nonce/expiry.

Plan consent never substitutes for PLAN_ITEM_ACTION or ACTION. CLI syntax is owned by CHAT 06; the semantic approval targets are separate even if a common approve/reject verb is used.

### 4.2 Duplicate detection

Duplicate detection is composed and read-only:

- WorkItemProvider searches GitHub Issues and returns TaskRef plus remote owner/status/dependency facts.
- Workspace/SCM provider searches active branches and open PRs and inspects base/head/changed paths.
- The application/engine combines candidates, records provenance and presents ambiguity to the operator.

If either GitHub or SCM search is unavailable or incomplete, the system cannot claim uniqueness and must not automatically create a new Issue. If multiple plausible candidates exist, pause for operator selection. Selecting an existing Issue reuses its TaskRef and history; it does not rewrite ownership or status.

A lost GitHub Issue-create response is reconciled by the same stable effect identity and deterministic marker. It is never blindly replayed.

### 4.3 Identity model and authority

| Identity | Meaning | Authority/persistence |
|---|---|---|
| RequestId | Correlation/idempotency identity for one user request | Correlation metadata; no request table |
| PlanId | Correlates one approved plan and its work items/runs | Correlation metadata; no plan table |
| TaskRef | Opaque remote work-item reference, initially owner/repo#issue_number | GitHub Issue is authoritative |
| RunId | One local execution instance for exactly one TaskRef | Stored in orchestrator.sqlite3 |
| AttemptId | One bounded executor attempt within a RunId | Stored as execution metadata |

A PlanId may correlate multiple independently owned TaskRefs and RunIds. One RunId always executes exactly one TaskRef. A TaskRef may have multiple historical runs, but at most one active run at a time.

GitHub owns task identity, owner, dependencies and status. SQLite never stores a writable copy of Issue title, owner, status, labels or dependencies. OpenSpec owns specification validity/archive state. RunState is local execution lifecycle only.

There is no plans table, task table or local task DAG. After TaskRef binding, approved OpenSpec artifacts plus linked GitHub Issues represent the plan. Pre-Run plan approval and effect records are stored only as scoped approval/effect metadata, not as a PlanPreview payload or second task registry.

### 4.4 Pre-Run approval/effect identity

A PLAN approval record binds RequestId, PlanId, canonical plan digest and scope digest.

A pre-Run Issue-create grant uses PLAN_ITEM_ACTION scope and binds:

- repository identity;
- approved PlanId and RequestId;
- deterministic plan_item_key and canonical work-item/item digest;
- action enum issue.create and canonical argument digest;
- stable provider effect/idempotency key;
- risk/policy version, approver UID, nonce and expiry.

TaskRef/RunId are absent because they do not yet exist; this is a typed pre-binding scope, not a wildcard. The provider receipt records the resulting TaskRef/Issue number. Issue.update requires an existing TaskRef. Post-binding actions require TaskRef, RunId, workspace/worktree, repository/branch/revision, exact action/target/argument digest and current lease/fencing token.

The approval surface has three distinct targets: PLAN consent by PlanId + plan/scope digest; pre-Run PLAN_ITEM_ACTION by RequestId + PlanId + approval_id + repository + plan_item_key + item/action digest + effect identity; post-binding ACTION by RunId + approval_id and the exact TaskRef/workspace/revision/action digest. All broker grants require state-owner UID, SO_PEERCRED peer verification, interactive local TTY and typed action + digest-prefix confirmation. Reject pipes, --yes, non-interactive, MCP and executor approval. If the PLAN_ITEM_ACTION grant is absent, Issue creation remains blocked.

The host persists a PLAN-scope effect intent before Issue.create. On a lost response, reconcile the same stable effect marker: exactly one matching Issue is recorded as success; proven absence may retry only under the same effect identity and a valid/re-authorized grant; ambiguous or multiple results become UNKNOWN + ESCALATED and are never blindly replayed.

## 5. Deployment and component architecture

The orchestrator is an internal package in the existing MCP Lab Core. It is invoked through the existing CLI and canonical MCP facade and driven by a local foreground worker runtime. It is not a new network service, broker daemon, message bus or distributed worker fleet.

~~~mermaid
flowchart TB
  U[Operator / AI client] --> F[Existing CLI + canonical MCP facade]
  F --> A[Pre-Run application workflow]
  A --> E[Deterministic Orchestrator Engine]
  E --> S[Scheduler + lease coordinator]
  E --> P[Host policy + approval broker]
  E --> W[WorkItemProvider]
  E --> O[SpecificationProvider]
  E --> C[ContextProvider]
  E --> G[Workspace / SCM provider]
  E --> V[VerificationProvider]
  E --> R[Executor registry]
  E --> D[(orchestrator.sqlite3)]
  R --> X[Long-running ExecutorAdapter]
  W --> GH[GitHub Issues]
  O --> OS[OpenSpec]
  C --> CBM[Codebase Memory]
  G --> Git[Git task worktree / commit]
  G --> PR[GitHub branch / Draft PR]
  V --> Local[Allowlisted local checks]
  V --> CI[GitHub Actions exact-head evidence]
  P --> OP[Trusted local operator CLI]
  X --> SB[Qualified OS sandbox / worker UID]
~~~

All domain/provider orchestration runs inside the existing Core. Executor and verification processes run behind explicit process/sandbox boundaries. A local worker may drive up to two independent task runs. It executes only an operator-approved plan and its declared TaskRefs; it does not scan every Issue or silently claim tasks.

### 5.1 Provider ports and responsibilities

| Port | Authority/responsibility | MVP boundary |
|---|---|---|
| WorkItemProvider | Search/read/create/update GitHub Issues; read owner/status/dependencies; append progress/evidence | GitHub Issues only; host-side action grants for remote writes |
| SpecificationProvider | Prepare/read/strict-validate/archive a change | Existing OpenSpec adapter |
| ExecutorAdapter | Health/preflight/start/events/inspect/interrupt/cancel/result; optional durable resume | Fake adapter, generic ELP/1 CLI adapter, one qualified local real adapter |
| ContextProvider | Return source evidence bound to Git SHA and exact path coverage | Existing Codebase Memory freshness/coverage gate |
| Workspace/SCM provider | Resolve approved workspace; create/inspect/preserve task worktree; diff/commit/push/Draft PR | Existing workspace resolver + host-side Git/GitHub adapter |
| VerificationProvider | Run allowlisted deterministic commands; collect exact-head Actions run/job/step evidence | Existing one-shot bounded runner + GitHub Actions evidence |
| StateStore | Run projection/version, attempts, journal, cursors, leases, approvals, effects, receipts | Separate execution-only orchestrator.sqlite3 |
| Policy/Approval | Evaluate risk/action scope, authenticate operator, issue/consume one-time grants | Host-owned broker and policy; executor cannot approve |

### 5.2 CLI and foreground worker boundary

The CLI is a short-lived request/response surface. `start` binds one approved PlanId and one repository-qualified TaskRef, persists the Run and returns its actual RunSnapshot; it does not allocate an executor session or run a polling/dispatch loop. The explicit `worker run --workspace-id <id> --plan-id <id> [--max-active <1|2>]` command delegates to a separate foreground runtime through a narrow application port, conceptually `run_foreground(workspace_id, plan_id, max_active) -> WorkerExitSummary`.

The CLI owns parsing, validation and safe DTO rendering; it never calls ExecutorAdapter, SQLite or GitHub providers directly and never implements scheduler polling/process supervision. The runtime owns the foreground loop, dispatch/lease orchestration, host-wide cap of two active workers, cancellation, graceful shutdown and restart reconciliation. It operates only on the explicit approved PlanId and its already-bound TaskRefs; it never scans all Issues, creates TaskRefs or widens the plan. `max_active` is constrained to 1..2.

On SIGINT/SIGTERM the runtime stops new dispatch and requests cooperative interruption. It reports PAUSED only after adapter acknowledgement and reconciliation; unknown process or side-effect outcomes escalate and preserve the worktree. On restart it reconciles the journal, lease/fencing state, adapter session, worktree and remote effects before dispatch. The runtime cannot approve grants; AWAITING_APPROVAL is returned to the trusted local operator CLI. No daemon, service, broker process or message bus is introduced.

The domain engine imports no GitHub SDK types, OpenSpec CLI flags, Codebase Memory response models, provider prompt syntax, ACP/OpenCode event classes or CLI transcript formats. Provider-specific payloads remain inside adapters and are normalized at their boundaries.

## 6. Immutable engine and scheduler contract

CHAT 05 owns the domain engine. The engine is a pure deterministic decision function over injected facts. It performs no network, filesystem, SQLite, subprocess, Git or MCP operations and imports no provider SDK/types.

### 6.1 EngineInput

EngineInput is an immutable, versioned value object containing:

- RunSnapshot: RunId, exactly one TaskRef, RunState, expected state_version, nullable current_attempt_id until the first attempt, pinned base/candidate revision, numbered attempt history, current lease/fencing reference and last durably consumed adapter sequence;
- optional read-only WorkItemSnapshot containing remote Issue owner/status/dependency facts and source updated marker;
- normalized executor event/result facts and typed verification/review/CI receipts;
- immutable approved plan/scope digest, registered workspace/repository identity, adapter ID/version/capability digest and policy/budget snapshot;
- explicit UTC now and correlation metadata.

Provider observations are ephemeral read-only snapshots, not a local task mirror. Refresh them before sensitive side effects. No secrets, provider SDK objects, raw transcripts, hidden wall clock or randomness enter the pure engine.

AttemptId and start key are absent until an executor attempt is allocated. The engine always operates on one bound TaskRef/RunId; it does not implement a PlanState API.

### 6.2 EngineDecision and SchedulerDecision

There is one canonical output DTO: EngineDecision. SchedulerDecision is a restricted alias/view over its scheduling variants, not a second serialized shape or independent state machine.

EngineDecision variants:

- DISPATCH: scheduler selection result containing exactly one TaskRef + RunId, candidate state versions and task/resource/capacity lease requests. It does not start an executor.
- START_EXECUTOR: a separate per-Run effect intent emitted only after the Run is leased, worktree is ready, adapter health/preflight and capability intersection pass, sandbox qualification passes and durable start intent/key/digest are persisted.
- TRANSITION: exact old/new phase and expected/next state version.
- WAIT, PAUSE, ESCALATE, NOOP, REJECT.
- STALE_PRECONDITION and INVALID_DECISION: typed no-mutation outcomes.

Every decision contains a stable reason code, required capabilities/evidence and optional deterministic next_eligible_at/resume_state. decision_id is deterministic from canonical input digest plus state_version; scheduling decisions use canonical SchedulerInput digest plus ordered candidate state versions. No random ID or hidden clock.

SchedulerInput is a separate immutable, canonically sorted snapshot of candidate RunSnapshots, read-only WorkItem observations, active leases/capacity, each adapter's max_parallel_sessions, approved priority/order, conflict keys and explicit UTC now.

Deterministic tie-break: approved priority/order, then canonical TaskRef, then RunId. DISPATCH selects one Run per decision; it does not grant multiple conflicting leases in one result. Unknown scope takes a workspace-exclusive lease. No LLM chooses priority, retries, lease ownership or completion.

The application orchestrator policy-checks effect intents, asks StateStore to compare-and-transition atomically, executes idempotent provider effects outside the database transaction and records the outcome. It must not report persistence success before StateStore confirms it.

## 7. RunState lifecycle and transition guards

Plan approval and task creation precede RunId creation. A per-TaskRef RunState begins only after an Issue is selected/created and bound.

| From | Required event/guard | To |
|---|---|---|
| RECEIVED | Run row created for exactly one TaskRef; approved plan/scope reference and workspace binding available | PREFLIGHT |
| PREFLIGHT | Refresh Issue/owner/dependencies; workspace identity and exact approved base SHA valid; OpenSpec link and adapter/policy refs verified | WAITING_DEPENDENCIES or READY |
| WAITING_DEPENDENCIES | All GitHub dependencies complete; owner/scope unchanged; no active duplicate RunId | READY |
| READY | Task + resource/path + capacity leases acquired | LEASED |
| LEASED | Private task worktree created and identity pinned; HEAD exactly equals approved base SHA | WORKTREE_READY |
| WORKTREE_READY | Adapter health/preflight + capability intersection + sandbox qualification pass; host validates StartRequest and persists start intent/key/digest | EXECUTING only after reconcile_start returns FOUND |
| EXECUTING | Terminal event observed; adapter inspect agrees; final adapter sequence is complete | COLLECTING |
| COLLECTING | Terminal result persisted; artifacts/untracked files/diff enumerated; all changed paths inside approved scope | LOCAL_VERIFYING |
| LOCAL_VERIFYING | Required deterministic local checks pass and receipts bind to candidate tree/commit subject | COMMIT_READY |
| LOCAL_VERIFYING | Actual executed check fails and bounded rework budget remains | REWORK_READY |
| COMMIT_READY | Host SCM commits the exact inspected tree; resulting commit SHA/tree is verified | COMMITTED |
| COMMITTED | Fresh read-only reviewer receives acceptance criteria + immutable commit diff | INDEPENDENT_REVIEW |
| INDEPENDENT_REVIEW | No blocking findings; review receipt binds to same commit SHA | DRAFT_PR_OPEN after separately approved push + PR-create host effects |
| INDEPENDENT_REVIEW | Blocking findings within bounded rework budget | REWORK_READY |
| REWORK_READY | Old session stopped/reconciled; new AttemptId/key; worktree reconciled; scope/plan digest unchanged | WORKTREE_READY |
| DRAFT_PR_OPEN | Captured PR head SHA equals reviewed commit SHA | CI_VERIFYING |
| CI_VERIFYING | Required exact-head checks have assigned runners, executed steps and pass; review receipt matches head; no blocking findings | ACCEPTED |
| CI_VERIFYING | Actual executed check fails and bounded rework budget remains | REWORK_READY |
| CI_VERIFYING | No runner or zero executed steps | BLOCKED with reason BLOCKED_INFRA |

Adapter preflight is a WORKTREE_READY guard, not a separate domain state. Artifact inspection is a COLLECTING guard. Local commit precedes independent review so the reviewer receipt binds to an immutable commit SHA. Push and Draft PR creation occur only after review passes and each remote write receives its own one-time grant.

### 7.1 Wait/recovery states

PAUSED, AWAITING_APPROVAL, RETRY_WAIT, BLOCKED and ESCALATED are nonterminal states and must retain an appropriate resume_state where safe.

- AWAITING_APPROVAL resumes only after a broker-authenticated grant for the exact pending action/target/argument digest. Denial, expiry or stale target never auto-approves.
- RETRY_WAIT is entered for safely retryable transient failures with a mandatory resume_state, stable failure class, attempt budget, deterministic next_eligible_at and recorded side-effect reconciliation. It resumes only after backoff, remaining budget, fresh preconditions and proof that the previous side effect is absent or idempotently reconciled.
- BLOCKED covers missing dependency or infrastructure, including zero-step CI. It resumes only after the blocker is resolved and all preconditions are revalidated.
- PAUSED resumes only after explicit operator action and full revalidation. If an active adapter must stop, interrupt acknowledgement/reconciliation is required before PAUSED.
- ESCALATED is not automatically resumable. It remains until explicit operator resolution supplies a safe next action. Unknown side-effect outcome, lost lease, unknown executor start, journal/state conflict or unprovable process death requires escalation.
- pause requests adapter interrupt (cooperative pause). Missing acknowledgement does not mean paused; unknown session state escalates.
- cancel requests terminal adapter cancel, bounded grace, process-group termination/reaping and safe side-effect reconciliation. Enter CANCELLED only after stop is proven and leases are safely released. Otherwise remain ESCALATED. Preserve Issue, branch, worktree and user changes.
- resume revalidates TaskRef, plan/scope digest, base SHA, lease and worktree. Use adapter durable_resume only when declared and qualified. Otherwise prove the old session stopped, reconcile worktree, allocate a new AttemptId and start a new session. Never replay an uncertain start.
- FAILED is a known terminal failure with no unresolved side effect (for example an actual executed failure after bounded rework budget). BLOCKED is a potentially resolvable external dependency/infrastructure condition. ESCALATED is ambiguous/unsafe state.
- ACCEPTED, FAILED and CANCELLED are terminal. BLOCKED, PAUSED, RETRY_WAIT and ESCALATED are nonterminal. No ordinary outgoing transition from terminal states.

## 8. Idempotency, stale preconditions and retries

### 8.1 Idempotency

- Issue create/update: stable effect key from approved plan digest + deterministic work-item key. After a lost response, search the marker and reconcile the remote Issue before retry.
- Executor start: stable key scoped to (RunId, AttemptId, operation=start). Persist key + canonical StartRequest digest before calling adapter. Adapter namespace includes adapter ID. Same key/digest returns the same handle; changed digest conflicts.
- reconcile_start returns FOUND(handle), NOT_STARTED (only with proof no session was created), or UNKNOWN. FOUND reuses the same session. NOT_STARTED may retry the same AttemptId/key/digest. UNKNOWN pauses/escalates. A new AttemptId requires proof old execution cannot continue and worktree reconciliation.
- Adapter event idempotency is distinct from start idempotency. Adapter sequence is monotonic per session/attempt and starts at 1. StateStore journal sequence is monotonic per RunId.
- Remote GitHub/SCM effects use stable effect ID + canonical argument digest. Host provider reconciles remote state before retrying an ambiguous push/PR/Issue write.
- Action grant is single-use, expiring and bound to TaskRef/RunId when present, workspace/worktree, repository, branch, base/head SHA, action enum, canonical argument digest, risk, policy version, approver UID, nonce and expiry.

### 8.2 Stale preconditions

- state_version mismatch: store returns conflict with no mutation; reload/reconcile and recompute.
- plan/scope digest changed: prior plan/action approval invalid; require new approval.
- base SHA moved or missing: block for coordinator re-pin; never auto-rebase.
- Task owner/status/dependencies/updated marker changed: refresh from GitHub; pause if scope/ownership/dependency decision changed.
- lease ID/fencing token/owner/expiry mismatch: stale worker cannot persist authoritative events or perform commit/push/PR.
- workspace/worktree identity, realpath, inode or symlink state changed: fail closed.
- adapter ID/version/capability digest changed: rerun preflight; do not dispatch against stale capability snapshot.
- verification/review/CI receipt SHA differs from candidate or PR head: reject evidence and return to the required stage.

### 8.3 Failure classes

- Retryable only for transient, side-effect-safe failures: connection reset, rate limit with retry-after, temporary provider unavailability, process-start failure proven before session creation or transient read-only inspection. Backoff is deterministic, capped and derived from explicit UTC now + immutable policy.
- Actual executed test failure or independent-review finding: bounded rework with a new AttemptId, fresh execution, fresh verification and fresh review.
- Infrastructure block: no runner/zero-step CI, unqualified sandbox, unavailable broker/credential boundary. Do not count as code failure or pass.
- Non-retryable/fail-closed: invalid input, unresolved duplicate/incomplete search, missing dependency, stale context/base, unsupported required capability, policy denial, approval rejection/expiry, path/scope escape, malformed/unknown protocol event, permission violation or state conflict.
- Ambiguous side effect or uncertain process death: ESCALATED, not automatic retry. Exhausted budget: ESCALATED with evidence bundle. Retry count derives from immutable attempt history, not a mutable duplicate counter.

## 9. ExecutorAdapter v1 and ELP/1

### 9.1 Adapter descriptor and capabilities

AdapterDescriptor contains stable adapter_id, SemVer adapter_version, contract_version executor/1, truthful capability set, max_parallel_sessions and config_schema_version. Registry resolves exact ID+version and rejects duplicate/conflicting registrations. Configuration negotiation may only reduce declared capabilities, never expand them.

Required MVP capabilities: preflight, start, ordered_events, inspect, interrupt, cancel, collect_result. The health(config) method is mandatory but is not a descriptor capability. approval_interaction is conditional and required when the approved plan may request host-mediated actions. durable_resume and usage_metadata are optional. Missing required capability is a typed preflight failure; no silent fallback.

### 9.2 Session and request contracts

SessionHandle contains adapter_id/version, handle_schema_version and opaque session_ref. It is never a PID, credential, transcript or raw provider object.

StartRequest is host-normalized and contains RequestId/PlanId/TaskRef/RunId/AttemptId, validated workspace/worktree ID and absolute path, base SHA, initial HEAD, allowed paths, task brief/acceptance/context refs, bounded wall-time/stdout/stderr/event-frame/pending-event budgets and sandbox_profile_id. Host builds and validates paths/argv/env/budgets. Model and engine cannot supply executable, cwd or environment overrides.

### 9.3 ELP/1 handshake and transport

The generic CLI adapter implements MCP Lab Executor CLI Protocol v1 (ELP/1):

1. Host launches the operator-configured executable with fixed argv, shell=False, validated worktree cwd and explicit allowlisted environment.
2. Host sends hello with protocol_version=elp/1 and a fresh nonce.
3. Child replies ready with the same version/nonce and its supported feature subset. Host intersects that subset with adapter descriptor and host policy; mismatch fails closed.
4. Host sends one start frame with engine-owned idempotency key, canonical request digest and normalized StartRequest. Host-only permits/approval objects are excluded.
5. Child stdout carries event frames only; first accepted event is session_started. Host stdin thereafter carries typed interrupt/cancel/approval_response/shutdown frames. Stderr is bounded/redacted diagnostics only.
6. health performs a bounded handshake + shutdown and never sends a work request. preflight checks executable identity/configuration, protocol version, required capability intersection, limits and host-qualified sandbox; it does not create a task session.

The API is host-internal, not MCP-callable. Host policy authorizes exact RunId/AttemptId, approved plan digest/scope, worktree identity, base SHA, executable config and sandbox before write-enabled start.

### 9.4 Event and result semantics

ExecutorEvent common envelope: stable event_id, session_ref, run_id, attempt_id, per-session sequence, schema_version, aware UTC occurred_at, typed kind and bounded JSON payload. Host adapter stamps actor/source=executor_adapter; child payload cannot impersonate trusted actor.

Closed event kinds:

- session_started: protocol_version + request_digest; sequence 1.
- output: stream stdout/stderr + text; untrusted display only.
- progress: message + optional bounded stage_label; informational only.
- approval_required: approval_request_id/action/target/canonical_args_digest/risk_tier/expires_at/explanation; nonterminal.
- approval_resolved: approval_request_id/decision approved|denied|expired + optional operation_result_ref; broker outcome only, no token or credential.
- usage: optional token/cost fields + required measurement_source; telemetry only.
- diagnostic: code/severity/message; bounded/redacted.
- session_interrupted: operation_id/stopped=true/exit_code; terminal after stop proof.
- session_completed: exit_code=0/result_digest/artifacts; terminal candidate success.
- session_failed: error_code/message + optional exit_code/result_digest; terminal failure fact.
- session_cancelled: operation_id/stopped=true/exit_code; terminal after process-group reap.
- session_timed_out: deadline_seconds/stopped=true/exit_code; terminal after timeout cleanup/reap.

Exactly one terminal event per session: interrupted, completed, failed, cancelled or timed_out. No event follows it. approval_required and approval_resolved are nonterminal. Unknown/malformed kinds, changed duplicates, sequence regression or event after terminal are ProtocolViolation.

ExecutorResult terminal outcomes are only SUCCEEDED, FAILED, INTERRUPTED, CANCELLED and TIMED_OUT. APPROVAL_REQUIRED is an event plus WAITING_APPROVAL SessionSnapshot state. UNKNOWN/LOST is a reconciliation/session-inspection state, not a terminal result; never fabricate a result.

SUCCEEDED requires session_completed, exit code 0, actual host-observed child exit 0 and matching result digest. Interrupted/cancelled/timed-out require the corresponding terminal event and confirmed process-group cleanup/reap.

SessionSnapshot adapter states are STARTING, RUNNING, WAITING_APPROVAL, INTERRUPTING, SUCCEEDED, FAILED, INTERRUPTED, CANCELLED, TIMED_OUT and LOST. They are not RunState.

### 9.5 Event cursor and process supervision

events(handle, after_sequence, limit) returns ascending events with sequence > cursor. Delivery is at-least-once with stable event_id/sequence. Adapter retains unacknowledged events and uses bounded backpressure. Cursor expiry is typed; no silent skip. The consumer advances only after StateStore commits normalized event + cursor atomically. Gaps/conflicting duplicates pause or escalate.

ELP/1 invalid version, nonce mismatch, malformed/oversized JSONL, invalid UTF-8, unknown frame/event, bad sequence, stdout prose, missing terminal event or event after terminal fails closed.

The process session concurrently drains stdout/stderr, enforces wall-time/frame/total-output/pending-buffer limits and uses a new process session. Cancel/timeout terminates the whole process group and reaps descendants. No PID is durable state. Generic CLI declares durable_resume=false by default; a process ID/group is not resumable after host restart.

Approval event is an untrusted request. Host broker decides and host provider performs privileged action. Adapter receives only approved/denied/expired outcome and opaque operation-result reference, never a grant or credential.

The deterministic fake adapter is the first test implementation. The generic CLI session adapter follows. ACP is a later time-boxed qualification experiment, not a core dependency. MCP is the tools/context surface, not the universal coding-agent session protocol. BMad Loop is a research reference, not a runtime dependency.

## 10. StateStore v2 and recovery

### 10.1 Storage boundary

Use a separate owner-only orchestrator.sqlite3 file inside the private MCP Lab state directory with an independent connection/schema version. Never open, alter, migrate or bump the workspace registry state.sqlite3 or state.py.

No task, plan or request table. One RunId maps to exactly one opaque TaskRef. One TaskRef may have multiple historical runs but at most one active run (partial unique index). RequestId/PlanId are correlation metadata only. AttemptId is a durable numbered attempt; retry count derives from attempt history.

### 10.2 Logical records

The v2 store contract includes:

- runs: run projection/version and execution references; no remote Issue fields.
- attempts: AttemptId/attempt_no, adapter identity, start key + request digest, resolution PENDING/FOUND/NOT_STARTED/UNKNOWN.
- executor_sessions: handle schema version, opaque session_ref, last_adapter_sequence_consumed and capability snapshot.
- events: per-RunId journal sequence/hash chain plus adapter event identity/attempt/session sequence.
- leases: resource, owner, expiry/heartbeat, fencing token/history.
- approval_requests: PLAN consent, PLAN_ITEM_ACTION before TaskRef binding and ACTION after binding; no secrets.
- effect_intents: REQUEST/PLAN/RUN scopes for host Issue create/update, push and Draft PR effects with stable effect identity, provider/operation, canonical args digest, redacted non-secret payload, reconciliation state and remote result reference.
- verification_receipts: immutable local/CI/independent-review evidence bound to exact SHA.

PLAN approval records bind RequestId + PlanId + plan/scope digest. PLAN_ITEM_ACTION pre-Run records bind RequestId + PlanId + plan_item_key + canonical item/action digest; absent RunId/AttemptId/TaskRef is lifecycle-specific, not wildcard. Issue.update requires an existing TaskRef. Post-binding ACTION records bind RunId/TaskRef/workspace/repository/branch/revision/action/digest.

There is no PlanPreview payload, task field mirror, credential, shell argv or pre-Run event journal. The per-RunId journal remains non-null, append-only and hash chained.

### 10.3 Event transaction and idempotency

Event envelope includes stable event ID, RunId, per-run sequence, schema version, UTC timestamp, actor/source, event kind, correlation ID, producer idempotency key, bounded redacted payload/evidence refs and per-run previous_hash/event_hash.

Adapter event sequence is per session/attempt; journal sequence is per RunId. Store accepts events in order, appends normalized journal event and advances last_adapter_sequence_consumed in the same transaction. Caller advances only after durable commit. At-least-once replay of the same event is idempotent; changed content, sequence regression/gap or expired cursor is a protocol conflict requiring reconciliation.

Start intent/key/digest is persisted before adapter start; start resolution is PENDING then FOUND / proven NOT_STARTED / UNKNOWN. Store never chooses retry.

One short BEGIN IMMEDIATE transaction validates expected state_version + current lease/fencing token, appends event and updates run projection/version atomically. No HTTP/Git/process/test operation runs inside a DB transaction. Store API has no event update/delete; DB triggers reject UPDATE/DELETE. Producer event key scope is (RunId, producer, key), distinct from executor-start idempotency.

### 10.4 Lease and recovery

Lease contains lease_id, resource type/key, owner RunId/AttemptId, expiry, heartbeat and monotonic fencing token. Acquire/renew/reclaim/release are atomic; reclaim increments token. Expiry is not proof executor stopped. Every host write and side effect validates current token.

On restart, reconcile journal, remote provider state, adapter session, lease, worktree HEAD/status and receipts. Durable resume only when declared and proven; otherwise the old process must be proven stopped before a new attempt or the run escalates.

### 10.5 Filesystem and migration policy

- Absolute configured state path; reject symlinked state/database paths.
- Owner-only parent/database modes 0700/0600; foreign keys; bounded busy timeout; FULL durability; stdlib sqlite3.
- Conservative default journal mode absent measured contention evidence.
- Migrations ordered, atomic, forward-only/non-destructive; unknown future version fails closed; failed migration rolls back; no auto-downgrade/history deletion.
- Hash chain is tamper evidence, not protection against a malicious same-UID owner.

The store supports bounded full-history list_runs(filters, cursor, limit), stable keyset order (created_at_utc, run_id), limit 1..100 and approved filters such as active_only, phases, workspace_id and opaque TaskRef. list_recoverable_runs remains a separate recovery query. Read DTOs do not expose absolute worktree paths, session_ref, PID, credentials or raw transcripts.

## 11. Leases and path/resource conflict oracle

Start with at most two active implementation workers per host. A task lease prevents two active runs for the same TaskRef. Project-capacity leases enforce the global worker cap. Adapter max_parallel_sessions is also enforced.

Resource scopes are typed; no glob/wildcard guessing:

- PATH_EXACT: one repository-relative file path.
- PATH_PREFIX: a directory path and all descendants.
- CONTRACT_KEY: a named shared interface/schema/API resource.
- WORKSPACE_EXCLUSIVE: unknown or unbounded scope; conflicts with every resource in that workspace.

Canonical path key is the raw Git repository-relative path represented with POSIX '/' separators. Reject absolute paths, NUL, empty paths, leading/trailing/repeated separators, '.' or '..' components and backslash ambiguity. Do not silently normalize unsafe input. Require a case-sensitive filesystem for the qualified Linux worker; fail preflight otherwise.

Compare path components, not string prefixes: PATH_EXACT conflicts on exact equality; PATH_PREFIX conflicts with itself and descendants at a '/' component boundary; CONTRACT_KEY conflicts only on the same canonical namespace/key; WORKSPACE_EXCLUSIVE conflicts with every scope in that workspace. Sort keys bytewise for deterministic decisions. Unknown task scope always takes WORKSPACE_EXCLUSIVE.

Lease keys use lexical Git path identity and do not follow symlinks. Host filesystem checks separately reject symlink/hardlink/parent-replacement escapes, pin worktree root identity and revalidate descriptor-relative/no-follow path and inode identity before write/commit/push. Any identity drift fails closed. This is a coordination oracle, not an OS sandbox substitute.

## 12. Workspace, SCM and delivery

- Only an operator-preapproved registered workspace ID can be selected. An executor cannot register arbitrary paths. The agent-callable workspace_register operation must be restricted to an operator-only channel or protected by a host-owned allowlist/approval that the agent cannot change.
- The base SHA must be explicitly approved by the coordinator and pinned in the plan/run before a worktree/branch is created. Missing, changed or ambiguous base blocks writes.
- One task branch and one isolated worktree per TaskRef/RunId under a separately controlled private worktree root. The executor receives access only to its own worktree.
- Git commands against untrusted repository content use fixed argv and an isolated HOME/config. Disable system/global config, hooks, fsmonitor, credential helpers, external diff/merge drivers, interactive prompts and unvetted clean/smudge filters. Do not execute submodule hooks or repository-controlled helpers.
- Revalidate worktree identity and lease fencing before commit/push/PR.
- Failed/cancelled worktrees and branches are preserved by default for inspection. Cleanup is a separate policy-authorized operation; never delete user changes automatically.
- Commit only after local verification and artifact inspection. Run a fresh independent review bound to the immutable commit SHA. Push and Draft PR creation are host-side remote writes behind separate action grants.
- PR links the Task Issue and OpenSpec change and records exact base/head SHA, scope, acceptance criteria, checks actually executed, review outcome, limitations and risks.
- After opening the Draft PR, collect GitHub Actions evidence for the exact head SHA. If CI fails with executed steps, route to bounded rework or escalation. If no runner/steps execute, mark BLOCKED_INFRA. Do not merge or close the Issue automatically.

## 13. Verification and independent review

Verification is independent of executor self-report.

1. Inspect actual worktree diff, untracked files, changed paths and generated artifacts. Reject out-of-scope changes before running checks.
2. Run only the operator-approved deterministic command profile with fixed executable/argv, explicit cwd, allowlisted environment, timeout/output/resource bounds and process cleanup.
3. Record command/check identity, exit result, tested revision and artifact references.
4. Commit the exact inspected tree locally.
5. Start a fresh read-only review session with acceptance criteria, actual diff and verification receipts. It must have a new session ID and no implementation transcript. The implementation executor cannot review/approve its own work.
6. Blocking findings return to bounded rework/verification or escalate; they cannot be silently waived by the executor.
7. Push/open the Draft PR only after independent review passes.
8. Query exact-head GitHub Actions run/check/job/step evidence. A valid pass requires an assigned runner and executed steps.
9. Accept the run only when local checks, independent review, Draft PR and required exact-head CI evidence all match the same candidate commit.

For evidence_kind=independent_review, VerificationReceipt contains host/provider-attested:
- review_session_id and implementation_session_id;
- subject_commit_sha;
- reviewer_adapter_id/version and reviewer_identity (or policy-defined reviewer principal);
- fresh_session=true, read_only=true, implementation_transcript_included=false (or equivalent verifiable context-profile evidence);
- outcome, blocking_finding_count and bounded evidence reference/digest.

The engine accepts the receipt only if review_session_id differs from implementation_session_id, subject SHA equals the committed candidate, and freshness/read-only/no-transcript are attested by trusted host policy, not executor prose. If the host cannot attest, evidence is invalid.

Completion gate: ACCEPTED only if local verification, independent review, Draft PR and required exact-head CI receipts all bind to the same commit SHA; CI runner is assigned, at least one step executed, all required checks pass and no blocking review remains. A moved PR head invalidates prior receipts. Run ACCEPTED does not close/merge the GitHub Issue or PR.

## 14. Security, approval and OS isolation

Effective authority is the intersection of operator-approved plan scope, adapter-declared capabilities and host sandbox/policy. Adapter capabilities never grant authority by themselves. Unknown operations, unsupported capabilities or weaker isolation fail preflight; no silent fallback.

### 14.1 Operator approval broker

The engine may request approval but cannot authenticate an operator or manufacture a grant.

The host-owned broker issues single-use, expiring grants. Post-binding ACTION grants bind TaskRef/RunId when present, workspace/worktree, repository, branch, base/head SHA, action enum, canonical argument digest, risk, policy version, authenticated approver UID, nonce and expiry. Pre-Run PLAN_ITEM_ACTION grants instead bind RequestId, PlanId, repository, deterministic plan_item_key, canonical item/action digest and effect identity; TaskRef/RunId are absent by design. The broker revalidates policy and current target/effect state and atomically consumes immediately before the side effect. Replay, changed arguments, stale SHA, cross-run/resource reuse, expiry and stale fencing fail closed.

The broker socket is in the state-owner runtime directory, mode 0700; socket mode 0600. It verifies SO_PEERCRED peer UID equals the configured state-owner UID. Never mount or forward the socket to the worker.

The approval CLI runs as the state-owner UID, requires isatty(stdin) and isatty(stdout), rejects pipes, --yes, non-interactive, remote/MCP and executor approval. It displays the exact target and action digest. Semantic targets are PLAN consent (PlanId + plan digest), PLAN_ITEM_ACTION (RequestId + PlanId + approval_id + repository + plan_item_key + item/action digest + effect identity), and ACTION (RunId + approval_id + TaskRef/workspace/branch/revision/action digest). Action grants require typed action + digest-prefix confirmation. Plan consent is not a substitute for either action grant.

Credentials remain host-side. Worker receives no GitHub token, SSH key, long-lived provider secret or inherited credential. Provider credentials are scoped to host adapters and approved endpoints. A child executor never receives them.

### 14.2 Worker identity and Linux sandbox qualification

Write-enabled autonomous execution requires a dedicated unprivileged worker UID/GID distinct from the MCP Lab state-owner/operator. The worker has no supplementary groups, login shell, sudo/polkit rights or Linux capabilities. It cannot access owner HOME/SSH/state DB/approval socket/host/container sockets/sibling worktrees.

The host creates the sandbox. Only the current task worktree is persistent writable project content; HOME/TMP are bounded private tmpfs; system/runtime mounts are minimal and read-only.

Minimum Linux qualification baseline:

- kernel 6.8+;
- pinned/verified bubblewrap or equivalent reviewed namespace sandbox;
- user/mount/PID/IPC/UTS/network namespaces, die-with-parent, dropped capabilities, no_new_privs and minimal /proc and /dev;
- no host /home, /root, /run, /var/run, /tmp, Docker sockets or arbitrary /etc bind mounts;
- Landlock ABI v1 feature probe;
- versioned seccomp-BPF denying namespace/mount changes, ptrace/process_vm, bpf/perf, keyring, module load and kexec;
- cgroup v2 CPU/memory/PID limits; bounded wall time, file descriptors, core, process count and output; hard disk quota;
- network default deny with no host loopback/private/link-local/metadata access. Provider traffic only via host-controlled egress proxy with adapter/stage/hostname/port allowlists, DNS/redirect revalidation and private-address blocking.

If any required feature is unavailable, host is NOT QUALIFIED and write-enabled execution/remote side effects remain disabled. No unconfined fallback. The bounded process runner is process supervision, not a sandbox.

### 14.3 Mandatory qualification tests and residual risks

Qualification tests cover:
- worker identity, groups, capabilities and no_new_privs;
- mount/filesystem boundary and owner-home/SSH/state/sibling/socket read isolation;
- absolute/.. /symlink/hardlink/parent replacement/proc-fd/outside-worktree write denial;
- network public/loopback/private/link-local/metadata/DNS-rebind/redirect denial;
- seccomp namespace/ptrace/BPF/keyring/module denial;
- CPU/memory/PID/FD/output/wall-time/disk quota;
- broker peer UID, socket isolation, TTY/pipe/--yes rejection;
- grant scope/replay/expiry/stale fencing;
- secret canaries absent from worker/prompt/logs/journal/DB/PR/artifacts;
- malicious Git hooks/config/filter/submodule fixtures not executed;
- fail-closed startup when any required feature is disabled.

Store an immutable redacted supervisor receipt bound to TaskRef/RunId/base/head/test-suite revision with kernel/distro, sandbox tool/profile hash, Landlock ABI, cgroup limits, UID/GID/groups/capabilities, mounts/namespaces, broker modes/peer checks, commands/exit codes and canary hashes.

Residual risks: same-UID state-owner compromise and host-kernel/sandbox escape are outside this MVP trust boundary; an operator can approve a harmful accurately displayed action; an allowed provider endpoint/adapter can return malicious data; shared-kernel side channels/resource contention remain. If hostile same-UID processes are in scope, require fresh OS account re-authentication (polkit/sudo or hardware-backed) before privileged writes.

Security design is confirmed by CHAT 10. **Sandbox and broker qualification have not been run; write-enabled autonomous execution remains NOT QUALIFIED and disabled.**

## 15. Failure taxonomy and recovery summary

Normalize failures into typed categories: invalid input, duplicate ambiguity, incomplete provider search, missing dependency, stale context/base, capability mismatch, policy denied, approval required/rejected/expired, provider unavailable, timeout, output/resource limit, lease lost, worktree conflict, executor protocol error, verification failure, review rejection, CI unavailable/failure and state conflict.

Retry only classified transient failures within a per-stage attempt budget and idempotency boundary. Test/review findings may return to execution for bounded correction. Policy denial, approval rejection, invalid input, unresolved duplicate, unknown state conflict and unsafe lease recovery do not auto-retry. Exhaustion pauses/escalates with the complete evidence bundle.

On restart, reconcile the last durable event with remote GitHub Issue state, adapter session inspection, lease fencing token, worktree identity/HEAD/status and verification receipts. Resume only if the adapter advertises durable resume; otherwise prove the old process stopped and start a new authorized attempt, or pause/escalate. Never blindly replay a non-idempotent remote write.

## 16. Staged implementation and migration

1. **Contracts and pure engine:** finalize product requirements, ports, transition table, error taxonomy and capability contract; test with fake adapters and an in-memory/test store.
2. **Durable execution state:** add isolated orchestrator.sqlite3, journal, idempotency, leases, approval/effect records and recovery tests.
3. **Qualified execution boundary:** implement dedicated worker identity, sandbox profile, approval broker and negative qualification tests. No write-enabled executor before this gate.
4. **Executor sessions:** add generic ELP/1 long-running CLI adapter with structured events and cancellation; qualify optional resume honestly; run ACP experiment separately.
5. **Provider integrations:** implement GitHub Issues, OpenSpec, Codebase Memory, Git/worktree, GitHub PR and Actions providers behind ports, reusing existing adapters where possible.
6. **Operator surface:** expose plan/preview/start/status/pause/resume/cancel/approve/inspect/evidence through existing CLI and canonical MCP facade.
7. **End-to-end PoC:** use fake adapter for repeatable offline E2E, then one operator-approved real adapter; deliver a Draft PR with exact commit/CI/review evidence.

Each stage uses the same contracts. No parallel rewrite, microservice, alternate task/spec database or Beads dependency is introduced.

## 17. Exact ownership and non-overlap matrix

| Owner | Exact owned paths | Exclusions |
|---|---|---|
| CHAT 02 / #151 | openspec/changes/universal-development-orchestrator/proposal.md; openspec/changes/universal-development-orchestrator/specs/user-workflow/spec.md | No architecture/module design |
| CHAT 03 / #152 | docs/research/bmad-loop-adaptation.md | Research only; no runtime dependency |
| CHAT 04 / #153 | openspec/changes/universal-development-orchestrator/design.md; docs/adr/0025-provider-neutral-development-orchestrator.md | No product/security spec, source, tests, provider or CLI |
| CHAT 05 / #154 | src/mcp_lab/orchestrator/__init__.py, domain.py, scheduler.py, engine.py; tests/test_orchestrator_engine.py | No adapter/store/CLI/Git/provider |
| CHAT 06 / #155 | dedicated orchestrator CLI module + tests/test_orchestrator_cli.py; minimal src/mcp_lab/cli.py registration after coordination | No server.py/MCP tools, provider or runtime internals |
| CHAT 07 / #156 | src/mcp_lab/orchestrator/executors/**; tests/test_orchestrator_executors.py | No _process.py, engine, store or MCP facade in #156 |
| CHAT 08 / #157 | src/mcp_lab/orchestrator/store.py, store_schema.py/migration module; tests/test_orchestrator_store.py | No state.py or workspace registry DB |
| CHAT 10 / #159 | docs/security/development-orchestrator-threat-model.md; security section of OpenSpec change | No source fixes or PR #149 |
| CHAT 11 / #160 | tests/orchestrator/** contract/recovery/adversarial tests and fixtures | No production modules or CLI/MCP latency benchmark |
| CHAT 12 / #161 | scripts/benchmarks/orchestrator_bench.py; docs/performance/orchestrator-baseline.md | No duplicate PR #28 harness |
| CHAT 13 / #162 | docs/guides/development-orchestrator.md; docs/guides/orchestrator-operations.md | No architecture/roadmap/research files |
| CHAT 14 / #163 | Read-only base/branch/PR lifecycle report and ADR reservation | No rebase/merge/close/delete or provider implementation in #163 |
| CHAT 15 / #164 | Independent review of PR #149 only | No orchestrator implementation |
| CHAT 16 / #165 | docs/testing/orchestrator-acceptance.md; tests/e2e/test_orchestrator_flow.py | No production modules; separate from CHAT 11 tests |

CHAT 04 owns only the two architecture deliverables. If a shared package file or integration shim is needed, request a coordinator-assigned path; do not edit another owner's file.

## 18. Missing integration issues for coordinator assignment

The current #151–#165 worker map does not assign four required end-to-end integration boundaries. CHAT 04 has proposed four separate follow-up Issues to CHAT 01 in #150. No owner or implementation permission is assumed until the coordinator creates each Issue, confirms the exact paths and assigns one owner.

1. **GitHub WorkItemProvider + MCP facade**
   - WorkItemProvider owns GitHub Issue search/list/read/create/update/progress, repository-qualified TaskRef normalization, search-completeness reporting, stable create idempotency/effect identity, provider receipts and lost-response reconciliation.
   - The MCP facade is transport only: map canonical MCP calls to application use cases and safe DTOs. It does not own EngineDecision/RunState, scheduling, Store, policy, approvals or direct GitHub side effects. MCP/executor-originated approval is forbidden; the local host broker remains the only action-grant authority.
   - Pre-Run Issue.create requires PLAN_ITEM_ACTION; post-binding Issue.update requires ACTION.
   - Proposed boundary: `src/mcp_lab/orchestrator/providers/work_items_github.py` and `src/mcp_lab/orchestrator/mcp.py`, with minimal registration in the existing `src/mcp_lab/server.py` and provider/facade-local tests. Do not introduce a second MCP server.

2. **Workspace/SCM provider**
   - Owns approved workspace resolution and host Git/worktree operations: validate base/revision, create/inspect/preserve task worktrees, enumerate diff/untracked paths, commit the exact inspected tree, push, create Draft PR, reconcile remote outcomes and safe cleanup; also searches active branches/PRs for duplicates.
   - It does not own GitHub Issue lifecycle, scheduler/RunState, executor sessions or approval policy. Remote writes require ACTION grants and stable effect identities.
   - Proposed boundary: `src/mcp_lab/orchestrator/providers/scm.py` plus SCM-local tests.

3. **Verification/Actions provider**
   - Owns allowlisted deterministic local verification and GitHub Actions exact-head evidence retrieval/normalization: workflow/job/step identity, tested SHA, conclusion, timestamps and infrastructure-unverified classification.
   - A failed job with zero executed steps is neither a source-test failure nor a pass.
   - It does not edit CI workflow configuration, own repository billing/permissions or decide domain completion.
   - Proposed boundary: `src/mcp_lab/orchestrator/providers/verification.py` plus provider-local tests. CI migration is a separate task.

4. **Local foreground worker runtime**
   - Owns the in-process driver and dispatch loop, host-wide maximum of two active implementation workers, lease renewal/release, cooperative cancellation, graceful shutdown and restart reconciliation.
   - The short-lived CLI remains request/response: `start` persists/returns RunSnapshot and never runs the worker loop. The explicit `worker run` entry point delegates to a narrow runtime port conceptually equivalent to `run_foreground(workspace_id, plan_id, max_active) -> WorkerExitSummary`.
   - Runtime is scoped to the explicit approved PlanId and already-bound TaskRefs in the selected workspace. It does not scan all Issues, create TaskRefs, silently claim work, or approve grants. `max_active` is 1..2 and cannot exceed the host cap of two.
   - SIGINT/SIGTERM stop new dispatch and request cooperative interruption. PAUSED is reported only after adapter acknowledgement and reconciliation; unknown outcomes escalate and preserve the worktree. Restart reconciles journal, lease/fencing, adapter session, worktree and remote effects before dispatch. No daemon, service, broker process or message bus is introduced.
   - CLI owns command parsing/validation/rendering and delegates; runtime owns the loop. Proposed boundary: `src/mcp_lab/orchestrator/runtime.py` plus runtime-local tests. It does not overlap CHAT 06's `cli.py`/root parser registration or CHAT 07's ELP/1 executor package.

These four proposed seams must be separate coordinator-created Issues with exact path ownership, explicit dependencies and one owner each. They are not absorbed into #154–#157 or #155. The path names above are proposals for coordinator approval, not authorization to create files.

The Round-3 CI migration (remove mandatory Beads lifecycle and add strict ORCH-001 OpenSpec validation) and independent review of PRs #166–#171 are two additional, separate follow-up Issues. #164 currently covers PR #149 only; CHAT 15 needs an explicit new assignment before reviewing #166–#171.

CHAT 11 owns the 34 run-level cross-interface scenarios. XID-04 (incomplete/unavailable GitHub Issue + SCM duplicate search before TaskRef binding) and XID-05 (lost Issue-create response/effect reconciliation before RunId exists) belong to the future WorkItemProvider/SCM application integration and #165 E2E, not CHAT 05 or CHAT 11.

## 19. Alternatives considered

- **Adopt BMad Loop directly:** rejected. It is an early open-beta research source, uses BMAD-specific work-source/deferred-work semantics and does not provide MCP Lab's GitHub Issue authority or remote PR/exact-head CI lifecycle. Reuse deterministic state transitions, fresh review sessions, artifact verification, journal/recovery, adapter-registry and worktree-preservation patterns only.
- **Vendor-specific orchestration engine:** rejected because it couples domain state and UX to one provider.
- **Use MCP as the agent-session protocol:** rejected. MCP is the tools/context integration surface, not a universal long-running coding-agent lifecycle. The Tasks extension (SEP-2663) is Final, but it models long-running MCP tool calls with cooperative cancellation; it does not define the complete coding-agent workspace/session/review/Git lifecycle.
- **Make ACP v2 mandatory:** rejected for MVP. The official v2 announcement labels it Preview; current v2 transport docs specify stdio, with remote Streamable HTTP tracked separately in an RFD. A retry of `session/new` may create a duplicate session; `session/resume` is idempotent; `session/prompt` accepts `idempotencyKey`, but a successful response confirms message insertion, not agent completion. ACP remains an adapter-specific qualification experiment, not a domain-engine dependency.
- **Use the existing one-shot process runner for agent sessions:** rejected because it has no live session, event cursor, caller cancellation or durable resume contract.
- **Create a separate orchestrator service/message broker:** rejected until a proven process/privilege/scale boundary requires it.
- **Create a local task database or use Beads:** rejected. GitHub Issues is canonical; SQLite stores execution state only.
- **Auto-merge or deploy after tests:** rejected. MVP stops at a reviewed Draft PR for human acceptance.

## 20. Acceptance and freeze conditions

Architecture is considered complete when the design and ADR are committed on the coordinator-approved base and one Draft PR contains only the two CHAT 04-owned paths.

The complete OpenSpec change (proposal, user-workflow spec, design and security spec) must pass:
~~~text
openspec validate universal-development-orchestrator --strict --json --no-interactive
~~~
The current CI strict-validation allowlist does not yet include universal-development-orchestrator. CHAT 02 identified this in #150; the coordinator must assign the workflow allowlist update to its CI owner after all change artifacts are present. CHAT 04 does not edit .github/workflows/ci.yml or claim native strict validation passed.

Implementation is considered complete only when ORCH-001 acceptance criteria in #150 are met with exact commit, verification, independent-review and CI evidence. An agent completion claim or zero-step CI job is not acceptance.

No implementation branch may be created from an unapproved or moved base. No merge, force-push, branch deletion, issue closure, release or deployment is authorized by this design.
