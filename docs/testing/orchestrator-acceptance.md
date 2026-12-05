# MCP Lab Development Orchestrator — end-to-end acceptance matrix

**Task:** CHAT 16 / GitHub Issue #165  
**Program:** ORCH-001 / parent Issue #150  
**Status:** Acceptance matrix synchronized to the current #151/#153/#159 draft contracts, including the #153 v1.7 approval model. E2E implementation and execution remain blocked on the integration gates below.  
**Scope owner:** CHAT 16 owns this document and, after the interfaces are integrated, only tests/e2e/test_orchestrator_flow.py.

## 1. Purpose and acceptance boundary

This matrix defines observable evidence that the Development Orchestrator works as one product from a user request to a verified, independently reviewed GitHub draft PR. It complements (and does not duplicate) CHAT 11's component/cross-interface contract suite.

A scenario passes only when the expected state and evidence are observed for the same request, TaskRef, RunId, candidate revision and (where applicable) PR head. Executor prose, a claimed percentage, an unassigned CI job, or a zero-step workflow is not evidence of success.

The MVP delivery outcome is a **draft PR ready for human review**. Merge, auto-merge, release and deployment are outside the workflow and require separate operator authorization.

## 2. Source of truth and design constraints

This matrix is derived from the current draft artifacts and cross-role decisions:

- **#151 / Draft PR #168:** product proposal and user-workflow specification. The current draft contains 17 requirements, 69 WHEN/THEN scenarios and 15 acceptance criteria. It remains a Draft PR, not an integrated contract.
- **#153 / Draft PR #170:** architecture design and ADR 0025. The current design includes the per-TaskRef RunState transition table, canonical EngineDecision, ExecutorAdapter ELP/1, Store v2, immutable-commit review order and the v1.7 three-class approval model. The PR remains Draft and the architecture is not yet formally frozen.
- **#159 / Draft PR #169:** security specification and threat model. The v1.7 PLAN_ITEM_ACTION semantics are confirmed by CHAT 10; worker UID, host broker and OS sandbox qualification remain NOT QUALIFIED.
- **#154, #155, #156 and #157:** current engine, CLI, executor and store contract discussions. CHAT 05 accepted the v1.6 engine decision contract and ELP/1; CHAT 08 confirmed Store v2. The corresponding production interfaces are not yet integrated into the canonical base. The task/156-provider-neutral-executor-adapter branch exists, but no PR for it was found in the inspected open-PR inventory.
- **#160:** QA's 34 run-level cross-interface scenarios and ownership boundary. XID-04/XID-05 are pre-Run WorkItemProvider/SCM cases and belong to this E2E layer after their implementation owner is assigned.
- **#150:** coordinator decisions, task ownership, approved base and program acceptance rules.
- **#163:** Git/base/branch/PR lifecycle reconciliation.

The following ownership rules are mandatory:

1. **GitHub Issues is the only task registry.** Issue number is the Task ID. Do not initialize, install, query or write Beads; do not create a second task tracker.
2. **OpenSpec owns specification artifacts.** A validated/archived OpenSpec change does not close or complete a GitHub Issue.
3. **SQLite owns execution state only.** It may store RequestId, PlanId, TaskRef, RunId, AttemptId, phase/version, event journal, leases, opaque executor session handles/cursors, approvals and verification receipts. It must not mirror Issue title, owner, status or dependencies as writable task data.
4. **Provider-neutral engine.** No model, vendor, CLI, prompt syntax, transport or transcript format may become a domain-engine dependency. BMad Loop is a source of design patterns only, not a runtime dependency, task tracker or mandatory framework.
5. **One modular monolith.** The MVP adds a bounded orchestrator module and local worker runtime to the existing MCP Lab Core; no separate network service or broker fleet is assumed.
6. **Fail closed.** Write-enabled autonomous execution remains disabled until the dedicated worker identity, qualified OS sandbox and host-owned approval broker are implemented and positively tested. An application allowlist or process timeout is not an OS sandbox.
7. **Bound concurrency.** Initial implementation concurrency is at most two workers. Unknown or overlapping scopes serialize.
8. **No destructive automation.** No merge, force-push, branch deletion, release, deployment or privileged host mutation without a separate, action-bound operator approval.

## 3. Revision and state vocabulary

### 3.1 Approved structural base for this task

- Base branch: perf/artifact-inventory-rebased-current-20261205
- Immutable base SHA: 9a8790941b79ede5dad3fdb5c4c4092ecb84692e6b6897c86c279f7bed7e07b0
- Task branch: task/165-orchestrator-acceptance
- Owned document: docs/testing/orchestrator-acceptance.md

The coordinator approved this SHA as a **structural development base**. It is not a CI-verified or test-passing baseline. PR #142 exact-head CI and Secret Scan were recorded as failing before any steps executed (runner_id=0 / steps=[]). That is infrastructure-unverified evidence, not a source-test failure and not a pass. No acceptance result in this document may upgrade that status.

### 3.2 Requirement IDs introduced by this matrix

The product draft in #151 names requirements but does not assign stable identifiers. The IDs below are local traceability IDs for this matrix; they are not canonical OpenSpec IDs. REQ-16 and REQ-17 were added to keep the matrix aligned to the two requirements now split explicitly in the current #151 draft while preserving the original local IDs.

REQ-08 covers the approved base SHA and task-worktree identity; REQ-16 separately covers host qualification of the worker identity, OS sandbox and broker. REQ-09 covers authorization targets and action grants; REQ-17 separately covers pause/resume/cancel lifecycle controls.

| ID | #151 requirement |
|---|---|
| REQ-01 | Workspace-scoped request intake |
| REQ-02 | Duplicate work is surfaced before task creation |
| REQ-03 | Clarification and plan preview |
| REQ-04 | GitHub Issues is the sole task authority |
| REQ-05 | OpenSpec owns the approved specification |
| REQ-06 | Dependency and conflict-aware scheduling |
| REQ-07 | Provider-neutral execution experience |
| REQ-08 | Exact revision and task-worktree isolation |
| REQ-09 | Explicit operator approvals and controls |
| REQ-10 | Deterministic local verification precedes immutable commit |
| REQ-11 | Fresh independent review gates remote publication |
| REQ-12 | Draft PR creation and exact-head CI are separate gates |
| REQ-13 | Honest progress and status reporting |
| REQ-14 | Recoverable and idempotent execution |
| REQ-15 | CLI and MCP are sufficient for MVP |
| REQ-16 | Write-enabled execution requires qualified isolation |
| REQ-17 | Pause, resume and cancel are explicit |

### 3.3 Canonical RunState lifecycle from #153

The current #153 design defines a **per-TaskRef** RunState. Request intake, duplicate detection, clarification, PlanPreview, PLAN consent, pre-Run Issue creation and TaskRef binding happen first in the application workflow; they are **not RunState phases**. No RunId, AttemptId or RunState row exists until one TaskRef is selected or created and bound. A PlanId may correlate multiple TaskRefs; one RunId always belongs to exactly one TaskRef.

The canonical forward path is:

~~~text
RECEIVED -> PREFLIGHT -> WAITING_DEPENDENCIES (when needed) -> READY
 -> LEASED -> WORKTREE_READY -> EXECUTING -> COLLECTING
 -> LOCAL_VERIFYING -> COMMIT_READY -> COMMITTED
 -> INDEPENDENT_REVIEW -> DRAFT_PR_OPEN -> CI_VERIFYING -> ACCEPTED
~~~

Key guards and rework edges:

- PREFLIGHT proceeds to READY only when Issue/workspace/base/OpenSpec/adapter/policy preconditions are valid and dependencies are complete; otherwise it may enter WAITING_DEPENDENCIES.
- WORKTREE_READY proceeds to EXECUTING only after adapter health/preflight, capability intersection, qualified sandbox, validated StartRequest, durable start intent and reconcile_start=FOUND.
- LOCAL_VERIFYING proceeds to COMMIT_READY only when required deterministic checks pass. An executed failure with remaining bounded rework budget enters REWORK_READY.
- COMMIT_READY commits the exact inspected tree. COMMITTED precedes INDEPENDENT_REVIEW so the fresh reviewer receives an immutable commit SHA.
- INDEPENDENT_REVIEW proceeds to DRAFT_PR_OPEN only with no blocking findings and after separately approved push and Draft-PR host effects. Blocking findings with budget remaining enter REWORK_READY.
- DRAFT_PR_OPEN proceeds to CI_VERIFYING only when the captured PR head equals the reviewed commit SHA. Executed CI failures may enter REWORK_READY; no runner or zero executed steps enters BLOCKED with reason BLOCKED_INFRA.
- PAUSED, AWAITING_APPROVAL, RETRY_WAIT, BLOCKED and ESCALATED are nonterminal wait/recovery states. RETRY_WAIT requires a safe transient failure, deterministic backoff, remaining budget and side-effect reconciliation. PAUSED requires interrupt acknowledgement and revalidation. Unknown/unsafe outcomes require ESCALATED.
- ACCEPTED, FAILED and CANCELLED are terminal. CANCELLED is allowed only after stop/reap and safe lease release are proven; otherwise the run remains ESCALATED.
- Executor SessionSnapshot states are a separate adapter lifecycle and must not be treated as RunState or terminal ExecutorResult values.

A negative scenario passes when the system blocks the unsafe transition and emits the required evidence. In particular, zero-step CI may pass the **fail-closed behavior test** only by remaining BLOCKED with reason BLOCKED_INFRA; it never passes the CI verification gate.

## 4. Test layers and execution policy

| Layer | Purpose | Owner | Execution policy |
|---|---|---|---|
| Component/unit | Deterministic engine transitions, adapter contract, store/journal/lease behavior, CLI behavior | CHAT 05 #154, CHAT 06 #155, CHAT 07 #156, CHAT 08 #157 | Offline, bounded, no paid/live agent calls |
| Security qualification | Approval identity, least privilege, sandbox escape negatives, credential isolation | CHAT 10 #159; implementation owner still requires coordinator assignment | Must prove OS-level boundaries; a profile name or app allowlist is insufficient |
| Cross-interface | Engine + adapter + store + CLI and adversarial/recovery behavior | CHAT 11 #160 | Fake providers/adapters and temporary repositories; no provider credentials |
| E2E deterministic | Full request-to-draft-PR workflow with fake executor and deterministic fake provider boundaries | CHAT 16 #165, after dependency integration | Offline by default; temporary repository; no real GitHub writes |
| Real-adapter qualification | Same lifecycle with one coordinator-approved real local adapter | Owner/adapter to be assigned after #152 research and operator availability check; CHAT 16 records acceptance evidence | Separate opt-in qualification; dedicated test repository/workspace and explicit action-bound approvals |
| Hosted CI qualification | Exact-head CI and Secret Scan with assigned runner and executed steps | Verification/Actions provider owner is not yet assigned; CHAT 09 #158 diagnoses runner allocation | Record run/job/runner/step evidence; zero-step jobs are unverified |

The deterministic E2E harness must use replaceable fake WorkItem, Specification, Workspace/SCM, Verification and Policy/Approval providers where those integrations are not yet available. The fake executor is mandatory for repeatable failure injection. A second fake executor implementation must be substitutable without changing engine code. The eventual PoC must additionally qualify one approved real adapter; this is not part of the current documentation-only stage.

No test in the default offline suite may create a real GitHub Issue, push a branch, open a real PR, or call a paid agent. Any later live-provider qualification is a separate, explicitly approved run. The fake WorkItem/SCM/Verification/Approval providers must model the same typed effect and approval identities without issuing live grants.

## 5. End-to-end scenario matrix

Each row is a future acceptance case for tests/e2e/test_orchestrator_flow.py. Owner-test references identify the lower-level suite or contract that must supply evidence; CHAT 16 owns the final E2E orchestration only after all gates are met.

| Scenario | Requirement | Expected workflow / RunState path | Required observable evidence / pass condition | Owner tests / evidence source |
|---|---|---|---|---|
| E2E-001 Registered workspace intake | REQ-01 | Pre-Run intake → RECEIVED → PREFLIGHT | Selected registered workspace ID, canonical root/repository identity, exact HEAD and clean/dirty condition are recorded and shown before planning. | Workspace/Context provider owner TBD; CHAT 11 #160 cross-interface; CHAT 16 #165 E2E |
| E2E-002 Unknown or unverifiable workspace | REQ-01 | RECEIVED → PREFLIGHT → BLOCKED | Intake stops before GitHub task creation or executor dispatch; no host-wide scan or silent workspace substitution; actionable operator error is recorded. | CHAT 10 #159 security requirements; workspace/MCP facade implementation owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-003 Likely duplicate found | REQ-02 | Pre-Run duplicate check → operator choice; bind existing TaskRef → RECEIVED | Candidate Issue plus relevant open PR/branch, owner, status, changed paths/base/head and match provenance/confidence are shown; if either provider is incomplete, uniqueness is unknown. No second Issue or dispatch occurs before operator choice. | WorkItem/GitHub provider and SCM provider owners TBD; CHAT 05 #154 duplicate-decision contract; CHAT 11 #160; CHAT 16 #165 |
| E2E-004 Reuse existing task | REQ-02 | Pre-Run TaskRef selection → RECEIVED | Existing Issue number remains TaskRef/Task ID; owner, status, scope and history are unchanged; no create-Issue call is made. Exactly one RunId is created only after TaskRef binding. | WorkItem provider owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-005 No duplicate found | REQ-02 | Pre-Run duplicate check → ephemeral PlanPreview → PLAN consent | Search completion evidence is recorded; a plan is presented; no TaskRef is created and no executor starts before explicit plan approval. | WorkItem provider owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-006 Duplicate source unavailable/incomplete | REQ-02 | DEDUPLICATING → BLOCKED | Provider/search error and incomplete-source status are visible; system does not claim uniqueness and does not create or dispatch new work. | WorkItem/SCM provider owners TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-007 Essential information missing | REQ-03 | Pre-Run clarification hold; no RunState exists | Operator receives a focused clarification request for missing outcome/workspace/scope/acceptance information; no guessed requirement, Issue or dispatch is produced. | CHAT 05 #154 planning/state tests; CHAT 06 #155 CLI tests; CHAT 11 #160; CHAT 16 #165 |
| E2E-008 Plan preview and approval | REQ-03 | Pre-Run PlanPreview → PLAN consent | Preview includes outcome, scope/non-goals, acceptance criteria, one owner per work item, dependencies, conflicts, risks, workspace/revision and verification plan; approve/revise/reject choices are explicit. | CHAT 05 #154; CHAT 06 #155; CHAT 11 #160; CHAT 16 #165 |
| E2E-009 Plan revised or rejected | REQ-03 | Pre-Run revise/reject; no TaskRef/RunId/AttemptId/RunState on reject | Revision returns to an ephemeral preview; rejection leaves no Issue, TaskRef, RunId, AttemptId, RunState, branch, worktree or executor. The pre-Run plan workflow has no RunState terminal value. | CHAT 05 #154 transition tests; CHAT 06 #155; CHAT 11 #160; CHAT 16 #165 |
| E2E-010 Approved work items created | REQ-04 | Pre-Run PLAN consent → OpenSpec/Issue binding → RECEIVED per TaskRef | Each independently owned item maps to exactly one GitHub Issue/TaskRef after explicit PLAN consent and a separate PLAN_ITEM_ACTION grant for each pre-Run issue.create; each has one accountable owner, bounded scope, acceptance criteria, dependencies and OpenSpec/PR links. A RunId is created only after its TaskRef is confirmed. | WorkItem provider owner TBD; CHAT 05 #154 idempotency; CHAT 11 #160; CHAT 16 #165 |
| E2E-011 Task status and owner are read from GitHub | REQ-04 | TASK_BINDING / status inspection (run phase unchanged) | Issue owner/status/dependencies displayed by the product match the provider response; SQLite stores only TaskRef and execution metadata, not a writable task-state mirror. | WorkItem provider owner TBD; CHAT 08 #157 store tests; CHAT 11 #160; CHAT 16 #165 |
| E2E-012 No Beads or secondary task tracker | REQ-04 | Intake/resume across any run phase | No Beads bootstrap, invocation or data store is used; no second task database/board or writable copy of Issue title/owner/status/dependencies is created. | CHAT 08 #157 data boundary; CHAT 10 #159 security review; CHAT 11 #160; CHAT 16 #165 |
| E2E-013 OpenSpec change linked to approved Issue | REQ-05 | Pre-Run specification/Issue linkage; RunState starts at RECEIVED after TaskRef binding | OpenSpec proposal and testable requirements are associated with the approved TaskRef; Issue links to the change; only after TaskRef binding does the per-TaskRef RunState begin; writes are confined to the approved branch/worktree and base. | SpecificationProvider implementation owner TBD; CHAT 02 #151 requirement source; CHAT 11 #160; CHAT 16 #165 |
| E2E-014 OpenSpec state differs from Issue state | REQ-05 | Status inspection; independent source states retained | OpenSpec validate/archive result and GitHub Issue status are shown separately; OpenSpec validation/archive alone does not mark the Issue or run accepted. | SpecificationProvider and WorkItem provider owners TBD; CHAT 05 #154 completion gate; CHAT 11 #160; CHAT 16 #165 |
| E2E-015 Unresolved dependency | REQ-06 | RECEIVED → PREFLIGHT → WAITING_DEPENDENCIES | Blocking Issue dependency is visible; no lease, worktree or executor dispatch occurs until dependency is satisfied or coordinator-authorized waiver is recorded. | CHAT 05 #154 scheduler tests; WorkItem provider owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-016 Overlapping task scopes | REQ-06 | WAITING_DEPENDENCIES → one task LEASED/READY; conflicting task WAITING/BLOCKED | Normalized path/interface/resource overlap is detected; only one conflicting task is dispatched, or an explicit integration decision is recorded. | CHAT 05 #154 scheduler; CHAT 08 #157 leases/fencing; CHAT 11 #160; CHAT 16 #165 |
| E2E-017 Unknown conflict scope | REQ-06 | READY → LEASED with WORKSPACE_EXCLUSIVE scope | Unknown scope is not assumed independent; scheduler pauses/serializes with a reason and lease evidence. | CHAT 05 #154 scheduler; CHAT 08 #157 lease tests; CHAT 11 #160; CHAT 16 #165 |
| E2E-018 Maximum implementation concurrency | REQ-06 | READY → LEASED | With more than two eligible tasks, no more than two implementation workers hold active capacity leases; remaining tasks wait deterministically. | CHAT 05 #154 scheduler; CHAT 08 #157 capacity leases; CHAT 11 #160; CHAT 16 #165 |
| E2E-019 Configured provider executes task | REQ-07 | WORKTREE_READY → EXECUTING → COLLECTING (only after preflight, sandbox, start-intent and start reconciliation gates) | Adapter ID/version and negotiated capabilities are recorded; normalized start/events/result are associated with TaskRef/RunId; provider-specific prompt/protocol details do not leak into engine state. | CHAT 07 #156 adapter contract; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-020 Required executor capability missing | REQ-07 | WORKTREE_READY → BLOCKED | Capability mismatch is reported before dispatch (or safely pauses the run); no silent adapter substitution or weakened requirement is allowed. | CHAT 07 #156 capability tests; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-021 Provider unavailable or disconnects | REQ-07 | EXECUTING → RETRY_WAIT / BLOCKED / ESCALATED | Last durable event/cursor, provider failure class and preserved task/worktree evidence are reported; retry is bounded and not started while an old session may still be active. | CHAT 07 #156 adapter recovery; CHAT 08 #157 journal; CHAT 05 #154 retry policy; CHAT 11 #160; CHAT 16 #165 |
| E2E-022 Exact base and isolated worktree | REQ-08 | READY → LEASED → WORKTREE_READY | Run records coordinator-approved immutable base SHA, task branch, worktree identity and lease/fencing token; worktree HEAD equals the approved base; only the current task worktree is writable and sibling/owner paths remain inaccessible. | SCM/worktree provider owner TBD; CHAT 08 #157 leases; CHAT 10 #159 isolation; CHAT 11 #160; CHAT 16 #165 |
| E2E-023 Base/workspace changes after planning | REQ-08 | Pre-Run re-plan or PREFLIGHT/WORKTREE_READY → BLOCKED | Stale/moved base or changed relevant workspace is detected before write/dispatch; run pauses and requests re-plan or explicit revised-base approval. | SCM/Context provider owners TBD; CHAT 05 #154 preconditions; CHAT 11 #160; CHAT 16 #165 |
| E2E-024 Approved plan boundaries enforced | REQ-09 | Pre-Run PLAN consent; no RunState until TaskRef binding | PLAN consent binds exact PlanId + canonical plan/scope digest and authorizes only the plan outcome/scope. It creates no Issue and grants no remote-write authority; subsequent execution cannot exceed the approved fields. | CHAT 10 #159 approval requirements; approval broker implementation owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-025 Scope/risk/target changes mid-run | REQ-09 | EXECUTING → PAUSED / AWAITING_APPROVAL | Material change pauses affected work; new approval is bound to the changed action/scope/revision; original plan approval is not reused as blanket authority. | CHAT 10 #159; approval broker owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-026 Executor requests approval | REQ-09 | EXECUTING → AWAITING_APPROVAL → EXECUTING or BLOCKED | Post-binding ACTION is a one-time host-broker grant bound to the exact TaskRef/RunId, workspace/worktree, repository/branch/revision, action/target/argument digest and lease/fencing token. State-owner UID, SO_PEERCRED, interactive TTY and typed action/digest confirmation are required; executor/MCP/pipe/--yes cannot approve or mint a grant. | CHAT 10 #159 security tests; approval broker owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-027 Privileged/destructive operation | REQ-09 | COMMIT_READY/DRAFT_PR_OPEN or relevant phase → AWAITING_APPROVAL | Merge, force-push, deletion, release, deployment or privileged host mutation is denied absent a separate action-bound grant; plan approval alone does not authorize it. | CHAT 10 #159; approval broker owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-028 Pause, resume and cancel controls | REQ-17 | EXECUTING → PAUSED (after interrupt acknowledgement) → revalidated resume, or CANCELLED (only after stop/reap and lease release) | Pause is not recorded until adapter interrupt is acknowledged; missing acknowledgement or unknown session state escalates. Cancel reaches CANCELLED only after bounded termination, process-group reap, side-effect reconciliation and safe lease release. Issue, branch, worktree and user changes are preserved. | CHAT 05 #154 transitions; CHAT 06 #155 CLI; CHAT 07 #156 interrupt; CHAT 08 #157 persistence; CHAT 11 #160; CHAT 16 #165 |
| E2E-029 Deterministic local verification | REQ-10 | COLLECTING → LOCAL_VERIFYING → COMMIT_READY | Allowlisted checks run against the exact candidate revision; each receipt records check/argv identity, exit result, tested SHA and artifact/log reference. | Verification provider owner TBD; CHAT 10 #159 command policy; CHAT 11 #160; CHAT 16 #165 |
| E2E-030 Required verification fails | REQ-10 | LOCAL_VERIFYING → REWORK_READY (budget remains), otherwise FAILED or ESCALATED as appropriate | Failed check and evidence are visible; run is not commit/review/PR-ready. An executed failure enters REWORK_READY only within the approved plan and remaining retry budget; otherwise it ends FAILED if known and side-effect-safe, or ESCALATED if ambiguous. | CHAT 05 #154 retry/completion gate; Verification provider owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-031 CI job has no runner or steps | REQ-10 | CI_VERIFYING → BLOCKED (reason=BLOCKED_INFRA) | Run records workflow/run/job IDs, exact head SHA, runner ID and executed-step count. runner_id=0 or zero steps is BLOCKED_INFRA: unverified infrastructure, neither a pass nor a source-test failure. | Verification/Actions provider owner TBD; CHAT 09 #158 runner diagnosis; CHAT 11 #160; CHAT 16 #165 |
| E2E-032 Executor claims success without receipts | REQ-10 | COLLECTING → BLOCKED / LOCAL_VERIFYING not entered | Missing required verification receipt prevents advancement to independent review, commit readiness or draft-PR readiness. | CHAT 05 #154 evidence gate; CHAT 07 #156 result contract; CHAT 11 #160; CHAT 16 #165 |
| E2E-033 Fresh independent review | REQ-11 | COMMITTED → INDEPENDENT_REVIEW | Review uses a fresh host-attested read-only session distinct from the implementation session, receives the actual immutable commit diff, acceptance criteria and verification receipts, and excludes the implementation transcript; the receipt binds to that exact commit SHA. | Reviewer integration owner TBD; CHAT 05 #154 completion gate; CHAT 11 #160; CHAT 16 #165 |
| E2E-034 Review requests changes | REQ-11 | INDEPENDENT_REVIEW → REWORK_READY (budget remains) or ESCALATED | Blocking finding is recorded against the reviewed commit SHA and routes to REWORK_READY with a new AttemptId, fresh verification and fresh review, or operator escalation; it cannot be silently waived by the executor. | Reviewer integration owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-035 Independent reviewer unavailable | REQ-11 | INDEPENDENT_REVIEW → BLOCKED | Run remains unverified; implementation executor cannot self-review or self-approve; missing reviewer capability is explicit. | Reviewer integration owner TBD; CHAT 10 #159 separation-of-duties controls; CHAT 11 #160; CHAT 16 #165 |
| E2E-036 Verified candidate becomes draft PR | REQ-12 | INDEPENDENT_REVIEW → DRAFT_PR_OPEN → CI_VERIFYING | Only after a passing host-attested review receipt does a separately approved push and Draft-PR create effect run. The PR links Task ID/OpenSpec and its head SHA must equal the reviewed commit SHA; title/body identify scope, acceptance, base/head SHA, checks actually run, review result, limitations and risks. | SCM/GitHub PR provider owners TBD; CHAT 14 #163 lifecycle constraints; CHAT 11 #160; CHAT 16 #165 |
| E2E-037 Draft PR creation unavailable | REQ-12 | COMMITTED → BLOCKED / actionable handoff | Verified commit SHA and evidence are preserved; no PR URL or PR-ready claim is fabricated; permission/connectivity failure and next action are reported. | SCM/GitHub PR provider owners TBD; CHAT 05 #154 state semantics; CHAT 11 #160; CHAT 16 #165 |
| E2E-038 Human acceptance remains pending | REQ-12 | DRAFT_PR_OPEN / CI_VERIFYING; not ACCEPTED until gates pass | Issue remains under GitHub's authoritative lifecycle; no automatic merge or Issue closure; draft PR is clearly labeled as awaiting human review. | WorkItem/SCM provider owners TBD; CHAT 05 #154 acceptance gate; CHAT 11 #160; CHAT 16 #165 |
| E2E-039 Honest run-status inspection | REQ-13 | Any non-terminal phase → status projection (phase unchanged) | Status includes stage/condition, TaskRef/owner, workspace, base/candidate SHA, executor, blockers, approval class/scope, last completed verification/review evidence and next action; PlanId/RequestId are correlation metadata only and no invented percentage is shown. | CHAT 05 #154 state projection; CHAT 06 #155 CLI; CHAT 08 #157 durable state; CHAT 11 #160; CHAT 16 #165 |
| E2E-040 Blocked/interrupted/failed status | REQ-13 | BLOCKED / ESCALATED / FAILED / RETRY_WAIT | Output identifies failure stage/type, last known progress, preserved artifacts and smallest recovery action; distinguishes product failure from missing external CI/runner evidence. | CHAT 05 #154 failure taxonomy; CHAT 06 #155 CLI; CHAT 08 #157 journal; CHAT 09 #158 CI diagnosis; CHAT 11 #160; CHAT 16 #165 |
| E2E-041 Process/host interruption | REQ-14 | Any nonterminal RunState → process/host loss → recovery reconciliation | On restart, last durable event sequence, TaskRef, RunId, workspace, pinned revision, lease and adapter session inspection are reconciled; uncertain side effects pause/escalate rather than being guessed. | CHAT 08 #157 journal/recovery; CHAT 07 #156 session inspection; CHAT 05 #154 recovery decisions; CHAT 11 #160; CHAT 16 #165 |
| E2E-042 Resume interrupted run | REQ-14 | PAUSED/RETRY_WAIT/BLOCKED → safe resume_state or new authorized AttemptId; ESCALATED requires explicit operator resolution | Durable resume is used only when the adapter advertises and is qualified for it; otherwise the old process/session is proven stopped, the worktree and remote effects are reconciled, and a new AttemptId is allocated. No duplicate Issue, active run, branch or PR is created. | CHAT 07 #156 resume/cancel contract; CHAT 08 #157 store; CHAT 05 #154 idempotency; CHAT 11 #160; CHAT 16 #165 |
| E2E-043 Cancelled/abandoned work preserved | REQ-14 | CANCELLED → preserved artifacts; cleanup separately authorized | Branch/worktree/partial changes remain inspectable by default; cleanup requires a distinct authorization and never silently discards user changes. | SCM/worktree provider owner TBD; CHAT 10 #159 policy; CHAT 11 #160; CHAT 16 #165 |
| E2E-044 CLI + MCP operation without GUI | REQ-15 | Plan/approval/start/status/pause/resume/cancel/handoff across lifecycle | Operator can complete supported MVP actions through CLI and/or canonical MCP surface; no browser dashboard is required; outputs and exit/error states are actionable. | CHAT 06 #155 CLI tests; MCP facade owner TBD; CHAT 11 #160; CHAT 16 #165 |

| E2E-045 Write-enabled execution without qualified isolation | REQ-16 | WORKTREE_READY → BLOCKED (security not qualified) | No write-enabled executor or approval-required remote side effect starts until worker UID, OS sandbox, filesystem/network/resource limits and host broker pass the required qualification profile; an application allowlist is not a sandbox. | CHAT 10 #159 qualification tests; security/runtime implementation owner TBD; CHAT 16 #165 |
| E2E-046 Pre-Run Issue creation requires PLAN_ITEM_ACTION | REQ-09 | Pre-Run: PLAN consent → PLAN_ITEM_ACTION → issue.create; no RunState yet | Grant binds RequestId, PlanId, approval_id, canonical repository, plan_item_key, item/action digest and stable effect identity. State-owner UID, SO_PEERCRED, interactive TTY and typed action/digest confirmation are required; missing/replayed/mismatched grants or MCP/executor/pipe/--yes attempts create no Issue. | CHAT 04 #153 v1.7; CHAT 06 #155; CHAT 08 #157; CHAT 10 #159; WorkItemProvider owner TBD; CHAT 16 #165 |
| E2E-047 Lost Issue-create response is reconciled | REQ-14 | Pre-Run effect reconciliation before TaskRef/RunId binding | Persist stable PLAN-scope effect identity before Issue.create. Exactly one matching Issue binds TaskRef without a second create; proven absence may retry only with the same effect identity and valid/re-authorized grant; ambiguous/multiple/unknown result becomes UNKNOWN/ESCALATED and is never blindly replayed. | CHAT 04 #153 v1.7; CHAT 08 #157 effect_intents; WorkItemProvider owner TBD; CHAT 16 #165 |
| E2E-048 Post-binding remote writes require ACTION | REQ-09 | Bound TaskRef/RunId → ACTION grant → approved remote effect | Issue.update, branch push and Draft-PR creation each require a separate one-time grant bound to exact TaskRef/RunId, workspace/worktree, repository/branch/revision, action/target/argument digest and lease/fencing token. PLAN consent and PLAN_ITEM_ACTION cannot substitute. | CHAT 04 #153 v1.7; CHAT 06 #155; CHAT 08 #157; CHAT 10 #159; provider owners TBD; CHAT 16 #165 |
| E2E-049 Issue.update after TaskRef binding but before RunId | REQ-09 | Pre-Run TaskRef-bound write; BLOCKED pending contract reconciliation | #159 permits RunId to be absent but requires exact TaskRef; #153 v1.7/#155 currently describe ACTION with RunId. No Issue.update occurs until CHAT 01/04/06/08 define the exact typed approval scope and effect identity. Never treat missing RunId as a wildcard or reuse PLAN_ITEM_ACTION. | CHAT 04 #153; CHAT 06 #155; CHAT 08 #157; CHAT 10 #159; CHAT 01 decision required; CHAT 16 #165 |
| E2E-050 Independent-review receipt is host-attested and commit-bound | REQ-11 | COMMITTED → INDEPENDENT_REVIEW | Receipt proves distinct review_session_id and implementation_session_id, fresh read-only reviewer identity/version, no implementation transcript, exact subject_commit_sha, outcome, blocking count and bounded evidence digest/reference. Executor assertions alone are insufficient. | CHAT 04 #153; CHAT 08 #157 VerificationReceipt; CHAT 10 #159; reviewer integration owner TBD; CHAT 16 #165 |
| E2E-051 Rework invalidates prior verification/review/CI receipts | REQ-11/REQ-12 | REWORK_READY → WORKTREE_READY → EXECUTING → COLLECTING → LOCAL_VERIFYING → COMMIT_READY → COMMITTED → INDEPENDENT_REVIEW → DRAFT_PR_OPEN → CI_VERIFYING | Any rework/new commit or PR-head movement invalidates old receipts. The new candidate SHA must pass local checks, receive a fresh independent review, be pushed/opened as Draft PR under separate grants, and pass exact-head CI again. | CHAT 04 #153; CHAT 08 #157 receipt persistence; CHAT 10 #159; CHAT 11 #160; CHAT 16 #165 |

## 6. Failure-injection catalogue

The deterministic E2E harness must be able to inject the following faults without calling a live provider:

| Fault | Injection point | Required invariant |
|---|---|---|
| Duplicate request replay | Intake / idempotency key | Same request reuses the same TaskRef/RunId policy outcome; no duplicate Issue or dispatch |
| Lost Issue-create response | WorkItem provider write boundary | Reconcile by stable request marker before retry; never blindly create a second Issue |
| GitHub search outage/incomplete pages | Duplicate detection | Mark uniqueness unknown and fail closed |
| OpenSpec validation failure | Specification preparation | No implementation dispatch; show validation evidence |
| Dependency remains blocked | Scheduler | No lease/worktree/executor start |
| Overlapping/unknown path scope | Conflict graph | Serialize or take exclusive workspace lease |
| Lease expiry / stale fencing token | Store/SCM side-effect boundary | Stale worker cannot transition, commit, push or create PR |
| Duplicate/out-of-order executor event | Event ingestion | Idempotent event handling; no duplicate transition or progress |
| Executor timeout/provider outage | Adapter session | Bounded retry or escalation; old session must be reconciled |
| Cancellation during execution | Adapter interrupt | Stop session; preserve worktree and branch |
| Crash after side effect but before receipt | Any remote-write boundary | Reconcile provider state before retry; no duplicate Issue/PR |
| Base SHA drift / dirty worktree | Preflight/worktree | Pause before writes and request re-plan/approval |
| Approval replay/expiry/argument mutation | Approval broker | Reject grant; no side effect |
| Attempt to read host secret/write outside worktree | OS sandbox | Deny and record security evidence; no write-enabled qualification if test fails |
| Verification command failure | Local verification | No review-ready or PR-ready state |
| CI runner missing / zero steps | CI collection | BLOCKED_INFRA/BLOCKED, never PASS |
| Reviewer unavailable/self-review attempt | Independent review | Block; implementation executor cannot approve itself |
| Draft PR API unavailable | PR creation | Preserve verified commit and provide handoff; do not claim PR exists |
| Crash/restart with no durable adapter resume | Recovery | Prove old session stopped before a new attempt; otherwise pause/escalate |

| PLAN consent used as Issue-create authority | Pre-Run approval broker | Deny; no Issue, TaskRef or RunId |
| PLAN_ITEM_ACTION absent, replayed or mismatched | Approval broker | Deny the side effect; no grant reuse |
| Lost Issue-create response | WorkItem effect reconciliation | Stable effect marker; bind one matching TaskRef or escalate ambiguous result |
| Issue.update before RunId | Approval-scope contract | Block until TaskRef-only approval scope is resolved; no RunId wildcard |
| Worker/sandbox qualification absent or fails | WORKTREE_READY security gate | No write-enabled executor or approval-required remote side effect |
| Review receipt uses wrong session/SHA or lacks host attestation | Independent review | Block remote publication; receipt is invalid |
| New commit or PR-head movement | Verification/review/CI receipts | Invalidate old receipts and repeat required gates |

## 7. Evidence receipt required for every E2E run

The E2E runner must emit a machine-readable receipt (JSON or equivalent structured artifact) with at least:

- Test run ID, scenario IDs, requirement IDs and pass/fail/blocked outcome.
- RequestId, PlanId, TaskRef (repository + Issue number), RunId and AttemptId.
- Registered workspace ID, canonical repository identity, worktree identity and exact base/candidate SHA.
- Branch name, lease ID and fencing token where applicable.
- Executor adapter ID/version, declared and negotiated capabilities, session handle reference (opaque; no secrets), event cursor and last durable event sequence.
- Approval request/grant reference and approval class (PLAN, PLAN_ITEM_ACTION or ACTION), exact bound target/action digest, expiry and authenticated approver identity where applicable; never store the grant secret or credential.
- Pre-Run effect identity, provider operation, reconciliation status and remote result reference; for Issue creation, resulting TaskRef/Issue number once confirmed.
- OpenSpec change reference and strict validation result where applicable.
- Verification check IDs/commands, exit codes, tested SHA, timestamps and artifact/log references.
- Independent-review receipt fields: distinct review_session_id and implementation_session_id, subject_commit_sha, reviewer adapter/version/identity, host-attested fresh/read-only/transcript-excluded flags, outcome, blocking count and bounded evidence digest/reference.
- Draft PR URL/number, base SHA and head SHA if a PR was actually created.
- CI workflow/run/job IDs, exact head SHA, runner ID, executed-step count and conclusion.
- Failure classification, retry count, preserved artifact locations and next operator action.

Evidence must be append-only or otherwise tamper-evident according to the final #157 store contract. Secrets, access tokens, private keys, unrestricted transcripts and unredacted sensitive environment values must not appear in receipts.

## 8. Ownership and integration dependencies

| Area | Current owner / issue | What this matrix expects | Status / caveat |
|---|---|---|---|
| Product workflow requirements | CHAT 02 / #151 / Draft PR #168 | 17 product requirements, 69 WHEN/THEN scenarios and 15 acceptance criteria | Draft open; not merged into the canonical base. Native strict OpenSpec validation remains unrun; exact-head Actions jobs have been zero-step runner-allocation failures. |
| Architecture and state model | CHAT 04 / #153 / Draft PR #170 | Provider ports, per-TaskRef RunState, EngineDecision, ELP/1, Store v2, approval/effect lifecycle and evidence gates | v1.7 semantics are present in the draft. PR remains Draft; formal architecture freeze still awaits reciprocal peer/CLI sign-off and coordinator decisions. |
| Deterministic engine | CHAT 05 / #154 | Legal transitions, scheduler, retries, idempotency and completion evidence | Domain contract accepted; implementation branch not found in the latest branch search. Implementation remains blocked on formal #153 freeze. |
| CLI | CHAT 06 / #155 | Plan consent, PLAN_ITEM_ACTION and ACTION semantics; start/status/pause/resume/cancel/approval surface | v1.7 CLI semantic sign-off remains outstanding; implementation branch not found in the latest branch search. |
| Executor adapter | CHAT 07 / #156 | Generic ELP/1 session contract, fake adapter and generic CLI adapter | task/156-provider-neutral-executor-adapter branch exists; no PR was found in the inspected open-PR inventory and the interface is not integrated into the canonical base. |
| Execution store | CHAT 08 / #157 | Store v2, PLAN/PLAN_ITEM_ACTION/ACTION approvals, REQUEST/PLAN/RUN effect intents, journal, leases and review receipts | CHAT 08 posted final Store v2 AGREE (#157 comment 7437852609); implementation branch not found in the latest branch search. |
| Runner / hosted CI | CHAT 09 / #158 | Real runner allocation and exact-head workflow/job/step evidence | Diagnostic report accepted; root cause remains blocked on owner-level billing/policy evidence. Zero-step jobs are not verification. |
| Security | CHAT 10 / #159 / Draft PR #169 | Threat model, pre-Run approval semantics, worker UID, OS sandbox and broker qualification | PLAN_ITEM_ACTION semantics confirmed. Linux/OS sandbox qualification has not occurred; write-enabled execution remains NOT QUALIFIED and disabled. |
| Cross-interface QA | CHAT 11 / #160 | 34 deterministic run-level contract/recovery/adversarial tests | Traceability is complete; implementation branch not found in the latest branch search and tests remain blocked on integrated interfaces. |
| Git/base lifecycle | CHAT 14 / #163 | Exact SHA, branch/worktree/PR safety contract | Canonical structural base remains approved; this is not a CI-verified baseline or merge permission. |
| E2E acceptance | CHAT 16 / #165 / Draft PR #167 | This matrix and later tests/e2e/test_orchestrator_flow.py | Matrix is updated here; E2E implementation/execution remains blocked. |

### 8.1 Provider/runtime ownership gaps requiring CHAT 01 assignment

The #153 architecture draft still identifies these implementation boundaries as unowned by a worker Issue:

1. GitHub Issues WorkItemProvider and GitHub PR/Actions provider.
2. Git/worktree Workspace/SCM provider.
3. Host approval broker, dedicated worker identity and qualified OS sandbox.
4. MCP facade integration and restriction of agent-callable workspace registration.
5. Local foreground worker runtime/orchestration driver.
6. OpenSpec and Codebase Memory provider integration wrappers, where implementation work is required.
7. Independent reviewer/session integration and exact-head VerificationProvider wiring.

CHAT 16 does not absorb these tasks. The coordinator must create bounded Issues or explicitly amend an existing assignment before implementation. The deterministic E2E suite may use fakes until those providers are delivered; live writes remain out of scope for the default offline suite.

### 8.2 Contract discrepancy requiring coordinator resolution

The current drafts contain a concrete approval-scope mismatch that must be resolved before implementing the affected E2E case:

- #159 security spec describes an existing GitHub Issue being updated **after TaskRef binding but before RunId creation**; RunId may be absent, but TaskRef is mandatory.
- #153 v1.7 describes post-binding ACTION as bound to TaskRef **and RunId**; #155's current CLI approval target is RunId + approval_id.
- #157 Store v2 confirms PLAN_ITEM_ACTION before TaskRef/RunId and ACTION after binding, but the latest confirmation does not define the TaskRef-only / pre-Run Issue.update approval target.

The coordinator/CHAT 04/06/08 must decide the exact typed approval scope and its persisted effect identity. Do not treat absent RunId as a wildcard, reuse PLAN_ITEM_ACTION (which is specifically for issue.create), or invent a new approval class locally. E2E-049 remains BLOCKED until this is reconciled.

## 9. Release gate

The E2E acceptance task can be marked accepted only when all of the following are true:

- [ ] #151 product requirements and #153 architecture contracts are reconciled and formally frozen; #154 exposes the implemented RunState enum/transitions used by the tests.
- [ ] #154 engine, #155 CLI, #156 executor adapter and #157 execution store are integrated at their approved interfaces.
- [ ] #159 confirms and qualifies the worker identity, OS sandbox, filesystem/network/resource boundary and host-owned approval broker. If not qualified, write-enabled autonomous execution remains disabled; only fail-closed negative tests may pass.
- [ ] #160 cross-interface contract/recovery/adversarial tests pass.
- [ ] Provider/runtime ownership gaps in §8.1 have assigned owners and integrated implementations, or the coordinator records a narrowly scoped test waiver that does not weaken safety invariants.
- [ ] The #159/#153/#155/#157 approval-scope discrepancy for Issue.update after TaskRef binding but before RunId is resolved and reflected in the test oracle.
- [ ] The deterministic offline E2E run is repeatable and covers all 51 scenarios plus the failure-injection catalogue.
- [ ] Duplicate intake does not create duplicate Issue/run/branch/PR; lost Issue-create responses reconcile by stable effect identity; restart recovery does not double-dispatch; provider substitution requires no engine changes.
- [ ] No run reaches ACCEPTED without deterministic local verification, a fresh host-attested independent review, an actual Draft PR identity and exact-head CI evidence all bound to the same commit SHA.
- [ ] The final PoC uses the fake executor plus a second substitutable fake executor, then one coordinator-approved real adapter in a separately authorized test environment.
- [ ] Exact candidate commit SHA, local test evidence, review receipt, CI run/job IDs, runner assignment and executed steps are attached. Required exact-head CI and Secret Scan must actually execute and pass; zero-step jobs remain blocked/unverified.
- [ ] No merge, force-push, branch deletion, release or deployment is performed by this task.

A negative scenario passes when the system blocks the unsafe transition and emits the required evidence. A blocked infrastructure gate is not converted into a pass by a successful mock test.

## 10. Current execution status and next steps

**Completed in this stage**

- Re-read parent #150, Role 16 Issue #165, the latest #151/#153/#159 draft artifacts and the relevant #154–#160 cross-role updates.
- Rechecked the canonical base, Role 16 branch, PR #167, open PR inventory and related worker branches for duplicate/overlapping E2E work.
- Updated the owned acceptance matrix to the current 17-requirement #151 draft and #153 v1.7 state/approval semantics.
- Expanded the matrix from 44 to 51 unique E2E scenarios, including pre-Run PLAN_ITEM_ACTION, lost Issue-create response reconciliation, sandbox qualification, host-attested review receipts and rework receipt invalidation.
- Corrected RunState paths: pre-Run planning/Issue binding is not RunState; immutable commit precedes independent review; remote push/Draft PR follows review; zero-step CI maps to BLOCKED/BLOCKED_INFRA.
- Recorded the unresolved TaskRef-only / pre-Run Issue.update approval mismatch in §8.2 for coordinator resolution.

**Current task state**

- Branch: task/165-orchestrator-acceptance
- Base branch: perf/artifact-inventory-rebased-current-20261205
- Exact base SHA: 9a8790941b79ede5dad3fdb5c4c4092ecb84692e6b6897c86c279f7bed7e07b0
- PR: #167, OPEN / DRAFT; keep draft.
- Owned path: docs/testing/orchestrator-acceptance.md only.
- No production code or E2E test file has been created.
- No application tests are claimed for this documentation-only update. Static matrix checks are recorded in the Issue/PR handoff after this commit.
- Exact-head CI/Secret Scan must be checked on the new commit. Previous PR #167 head jobs had runner_id=0 and zero steps; those results are infrastructure-unverified, not passes.

**Still blocked**

- Do not create tests/e2e/test_orchestrator_flow.py until #154/#155/#156/#157 interfaces are implemented and integrated, #153 is formally frozen, and #160's cross-interface tests provide passing evidence.
- Do not implement E2E-049 until the coordinator resolves the pre-Run Issue.update approval-scope mismatch in §8.2.
- Do not perform live GitHub writes or live-agent execution in the default E2E suite.
- Do not enable write-enabled autonomous execution until #159's worker UID, OS sandbox and host-owned approval broker pass the required qualification tests.
- Provider/runtime ownership gaps in §8.1 still require coordinator assignment.
- Do not claim CI verification until a real runner executes steps and the exact-head checks pass.

**Next action:** ask CHAT 01 to resolve the Issue.update approval-scope mismatch and assign the missing provider/runtime issues; then wait for the frozen contracts and integrated interfaces before implementing the E2E test file.
