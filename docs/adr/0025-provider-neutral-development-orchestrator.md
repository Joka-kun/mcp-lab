# ADR 0025: Provider-neutral Development Orchestrator inside the MCP Lab modular monolith

- **Status:** ORCH-001 v1.7 normative architecture contract; final reciprocal CHAT 05/08 sign-off and independent Draft PR review pending
- **Date:** 2026-12-05
- **Decision owner:** CHAT 04 — System Architect
- **Related:** ORCH-001 / #150; #151 product workflow; #152 executor/BMad research; #153 architecture; #154 engine; #155 CLI; #156 executor adapter; #157 store; #159 security; #160 contract tests; #163 Git/base lifecycle; #165 E2E acceptance.

## Context

MCP Lab already provides one MCP Core, operator CLI, registered-workspace registry, bounded OpenSpec lifecycle, revision/coverage-gated Codebase Memory integration, a bounded one-shot process runner and Git/GitHub collaboration. It does not yet provide one deterministic workflow from an operator request to an independently reviewed, verified Draft PR.

The workflow must coordinate tasks without duplicating GitHub Issues, specifications, code graphs or agent methodology. It must support replaceable local executor runtimes without binding domain state to a provider's CLI, model, prompt format or transcript protocol. It must survive interruption, prevent duplicate dispatch and remote writes, isolate untrusted repository code, and require evidence rather than agent self-attestation.

Research of BMad Loop identified useful patterns: deterministic state transitions, bounded retries, separate development/review sessions, artifact verification, append-only journaling/recovery, adapter/transport separation and worktree preservation. Its BMAD-specific work source/deferred-work semantics and early open-beta maturity do not fit MCP Lab's authority model or remote PR/exact-head CI lifecycle. BMad Loop is therefore a research reference, not a runtime dependency, task tracker or source of copied code.

## Decision

### 1. Keep one modular monolith

Add a bounded Development Orchestrator domain inside the existing MCP Lab Core and invoke it through the existing canonical CLI/MCP surfaces. Use a local foreground worker runtime. Do not introduce a network service, message broker, agent framework, distributed worker fleet or second server for MVP.

The short-lived CLI remains request/response: `start` persists and returns the actual RunSnapshot but does not execute the worker loop. A distinct `worker run` command delegates to the in-process foreground runtime through a narrow application port, conceptually `run_foreground(workspace_id, plan_id, max_active) -> WorkerExitSummary`; CLI owns parsing/rendering, not scheduler polling or process supervision. The runtime is scoped to an explicit approved PlanId and its already-bound TaskRefs, enforces `max_active` 1..2 and the host-wide cap of two, handles cooperative cancellation/graceful shutdown/restart reconciliation, and cannot approve grants. No daemon or service is added.

### 2. Make orchestration deterministic and provider-neutral

The engine owns legal RunState transitions, scheduling decisions, idempotency, retry budgets, pause/escalation and completion gates. LLMs and executors may propose plans/code and emit normalized events; they cannot set authoritative state, approve themselves, extend permissions or self-certify completion.

There is one canonical EngineDecision DTO. DISPATCH selects one TaskRef/RunId and lease requests; START_EXECUTOR is a separate effect intent after all gates pass. SchedulerDecision is a restricted alias/view over the scheduling variants, not a second serialized shape.

### 3. Preserve existing authorities

- GitHub Issues own Task ID, task owner, dependencies and task status. There is no Beads and no local writable task mirror.
- OpenSpec owns specification/change artifacts and lifecycle.
- Codebase Memory owns its derived code graph and revision/coverage receipts.
- Git owns source history/worktrees.
- GitHub owns remote branches/PRs/Actions evidence.
- SQLite stores execution metadata only.
- Executor adapters own provider protocol/session supervision, not scheduling, approval, task state or completion.

### 4. Separate pre-Run planning from per-task execution

PlanPreview/plan approval occurs before TaskRef/RunId/AttemptId exist. One approved PlanId may correlate multiple independently owned GitHub Issues. Each RunId executes exactly one TaskRef. PlanId/RequestId are correlation metadata only; no plans/tasks table or local task DAG is introduced.

ORCH-001 v1.7 defines exactly three non-interchangeable authorization targets. PLAN consent is bound to RequestId + PlanId + canonical plan/scope digest; it confirms the plan only, creates no Issue and grants no side-effect authority. PLAN_ITEM_ACTION is a single-use pre-binding host-broker grant for exactly one Issue.create, bound to RequestId + PlanId + approval_id + canonical repository + deterministic plan_item_key + canonical item/action digest + stable effect/idempotency identity + action/risk/policy/approver UID/nonce/expiry. TaskRef/RunId/AttemptId are absent by design, not wildcards; the resulting TaskRef is recorded in the provider effect receipt. ACTION is a single-use post-binding host-broker grant for one exact host-side effect, bound to TaskRef + RunId + workspace/worktree + repository/branch/revision + action/target/argument digest + lease/fencing token + approver/risk/policy/nonce/expiry. PLAN consent never substitutes for either action grant. The broker verifies the state-owner UID via SO_PEERCRED, requires a real interactive local TTY, displays the exact target/action digest and requires typed action + digest-prefix confirmation. Reject pipe, --yes, non-interactive, MCP and executor approval. A lost remote response is reconciled through stable effect identity; it is never blindly replayed.

### 5. Use replaceable provider ports

Define WorkItemProvider, SpecificationProvider, ExecutorAdapter, ContextProvider, Workspace/SCM provider, VerificationProvider, StateStore and Policy/Approval boundaries. The MVP implementations use GitHub Issues, OpenSpec, Codebase Memory, local Git/worktrees + GitHub PR/Actions, one qualified local executor and a host-owned approval/sandbox boundary.

The domain engine imports no GitHub SDK types, OpenSpec CLI flags, Codebase Memory response models, provider prompt syntax, ACP/OpenCode event classes or CLI transcript formats.

### 6. Keep one-shot commands separate from long-running executor sessions

Reuse the existing synchronous bounded process runner for short preflight/helper commands and deterministic verification. Define a distinct long-running ExecutorAdapter with health, preflight, idempotent start, ordered events/cursors, inspect, interrupt, cancel, result collection and optional evidence-backed durable resume.

The generic CLI adapter uses ELP/1: fixed operator-configured argv, shell=False, nonce-checked JSONL handshake, structured stdout events/results, bounded stderr diagnostics, event sequence/backpressure, time/output/resource limits and process-group termination/reaping. A PID is never a durable resume handle. ACP is a later qualification experiment, not a mandatory engine dependency.

### 7. Isolate execution state

Use a separate owner-only orchestrator.sqlite3 in the private MCP Lab state directory with an independent schema lifecycle. Do not modify the workspace registry state.sqlite3 or its PRAGMA user_version.

Persist Run/Attempt projections, append-only journal, opaque adapter session handles/cursors, leases/fencing tokens, PLAN/ACTION/PLAN_ITEM_ACTION approval metadata, REQUEST/PLAN/RUN effect intents and verification/review receipts. Do not persist a local plan/task table, remote Issue title/owner/status/dependencies, secrets, shell argv or unrestricted transcripts.

Event append and RunState compare-and-transition commit atomically. External HTTP/Git/process work never occurs inside a SQLite transaction. Lease fencing prevents stale workers from publishing authoritative events or performing side effects.

### 8. Require explicit operator approval and qualified OS isolation

The host-owned approval broker issues single-use expiring grants bound to the exact task/run/workspace/worktree/repository/branch/revision/action/argument digest/risk/policy/approver/nonce. It verifies the state-owner peer UID and atomically consumes a grant immediately before the side effect. Executors cannot approve themselves.

Write-enabled execution requires a dedicated unprivileged worker UID, owner-only broker socket, interactive state-owner TTY confirmation and a qualified Linux sandbox with only the task worktree writable, private HOME/TMP, no operator credentials/state/approval socket/sibling worktrees, bounded resources and default-deny network egress.

The minimum qualification profile and negative tests are defined in the architecture and CHAT 10 threat model. If any required feature is unavailable, autonomous write execution remains disabled; no unconfined fallback is permitted. The sandbox and broker have **not** yet been implemented or qualified.

### 9. Verify immutable artifacts and stop at a Draft PR

Inspect the actual diff/untracked files and reject out-of-scope paths. Run allowlisted deterministic local checks. Commit the exact inspected tree locally, then perform a fresh read-only independent review bound to the immutable commit SHA. Push and Draft PR creation require separate host action grants. Verify GitHub Actions for the exact PR head SHA.

A valid CI pass requires an assigned runner and executed steps. Zero-step jobs are infrastructure-blocked, not passes or source-test failures. Run acceptance requires local verification, independent review, Draft PR and exact-head CI receipts for the same SHA. Do not auto-merge, close Issues, release or deploy.

### 10. Bound the MVP

One registered workspace/repository per run; one configured local real adapter; CLI + canonical MCP; maximum two active implementation workers; no GUI, remote worker fleet, multi-repository scheduling, second task tracker/database, Beads, automatic merge, release or deployment.

## Consequences

### Positive

- One deterministic control plane coordinates existing tools without duplicating their authorities.
- A second executor can be added by registering an adapter; engine state and policy do not change.
- GitHub Issues remain the only task source of truth; SQLite remains execution state.
- Exact revision, lease, approval, artifact, review and CI evidence makes duplicate dispatch and unsafe completion harder.
- The system can start with a fake adapter and one qualified local adapter without requiring multiple vendors or 15 concurrent agents.
- The architecture remains a local modular monolith and can be implemented incrementally.

### Costs and limitations

- Dedicated worker identity, OS sandbox, approval broker and host-side provider adapters are required before write-enabled autonomous execution is qualified.
- GitHub Issue/PR/Actions, Git/worktree, approval/sandbox, MCP facade and local worker-runtime integration are not all covered by current worker Issues. CHAT 04 proposed separate follow-on issue scopes/owners in #150; the coordinator must create/assign them.
- ACP and HTTP/API support require versioned capability negotiation and implementation-specific conformance tests; neither becomes a mandatory domain-engine dependency.
- A separate execution DB adds schema/migration/backup responsibilities, but avoids coupling orchestration migrations to the workspace registry DB.
- If the host cannot establish sandbox/approval boundaries or exact-head CI does not execute, the workflow pauses rather than silently weakening controls.

## Alternatives considered

- **Adopt BMad Loop directly:** rejected due BMAD-specific work source/deferred-work semantics, early open-beta maturity and missing GitHub Issue/remote PR/exact-head CI lifecycle.
- **Vendor-specific engine:** rejected because it couples domain model, persistence and UX to one provider.
- **Use MCP as the agent-session protocol:** rejected; MCP is a tools/context integration surface, not a universal long-running coding-agent session protocol. The Tasks extension (SEP-2663) is Final, but it models long-running MCP tool calls with cooperative cancellation, not the complete coding-agent workspace/session/review/Git lifecycle.
- **Make ACP v2 mandatory:** rejected for MVP. The official v2 announcement labels it Preview; current v2 transport docs specify stdio, with remote Streamable HTTP tracked separately in an RFD. A retry of `session/new` may create a duplicate session; `session/resume` is idempotent; `session/prompt` accepts `idempotencyKey`, but a successful response confirms message insertion, not agent completion. ACP remains an adapter-specific qualification experiment, not a domain-engine dependency.
- **Use the existing one-shot process runner for agent sessions:** rejected because it has no live session, event cursor, caller cancellation or durable resume contract.
- **Create a separate orchestrator service/message broker:** rejected until a proven process/privilege/scale boundary requires it.
- **Create a local task database or use Beads:** rejected; GitHub Issues is canonical.
- **Auto-merge/deploy after verification:** rejected; MVP ends at a reviewed Draft PR for human acceptance.

## Rollout

1. Finalize product requirements, ports, transition table, error taxonomy and capability contract; test with fake adapters and an in-memory/test store.
2. Add isolated orchestrator.sqlite3, journal, idempotency, leases, approvals/effects and recovery tests.
3. Qualify dedicated worker identity, sandbox profile, approval broker and negative tests before write-enabled execution.
4. Add generic ELP/1 CLI session adapter with structured events and cancellation; qualify optional resume honestly; run ACP experiment separately.
5. Implement GitHub Issues, OpenSpec, Codebase Memory, Git/worktree, GitHub PR and Actions providers behind ports, reusing existing adapters.
6. Expose plan/preview/start/status/pause/resume/cancel/approve/inspect/evidence through existing CLI and canonical MCP facade.
7. Run repeatable fake-adapter E2E, then one operator-approved real adapter and produce a Draft PR with exact commit/CI/review evidence.

Each stage preserves the same contracts. No parallel rewrite, microservice or alternate task/spec database is introduced.

## Base and verification note

The coordinator-approved structural base for this task is branch perf/artifact-inventory-rebased-current-20261205 at SHA 9a8790941b79ede5dad3fdb5c4c4092ecb84692e6b6897c86c279f7bed7e07b0. CHAT 14 confirmed ADR 0025 and the one-task/one-branch/one-worktree/one-Draft-PR lifecycle.

PR #142 exact-head CI and Secret Scan were reported with runner_id=0 and zero executed steps. This ADR does not claim that base has passing CI. No implementation branch may be created from a moved/unapproved base. No merge, force-push, branch deletion, issue closure, release or deployment is authorized.

## Acceptance

The complete OpenSpec change must pass openspec validate universal-development-orchestrator --strict --json --no-interactive after proposal, user-workflow, design and security artifacts are assembled. The current CI strict-validation allowlist does not yet include this change ID; the coordinator must assign that workflow update to its CI owner. This ADR does not claim native strict validation passed.

The decision is implemented only when ORCH-001 acceptance criteria in #150 are met with exact commit, verification, independent-review and CI evidence. An agent completion claim or a zero-step CI job is not acceptance.
