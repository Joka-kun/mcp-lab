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
- **#153 / Draft PR #170:** architecture design and ADR 0025. The current design includes the per-TaskRef RunState transition table, canonical EngineDecision, ExecutorAdapter ELP/1, Store v2, immutable-commit review order and the v1.7 three-class approval model. The PR remains Draft. Formal freeze is still blocked because §14.1 retains ambiguous “when present” ACTION wording; CHAT 05 and CHAT 10 require both TaskRef and RunId.
- **#159 / Draft PR #169:** security specification and threat model. CHAT 10 confirms PLAN_ITEM_ACTION is exactly one pre-Run `issue.create`, and ACTION requires both TaskRef and RunId. Worker UID, host broker and OS sandbox qualification remain NOT QUALIFIED.
- **#154, #155, #156 and #157:** CHAT 05 has explicitly agreed with v1.7 and the minimal root CLI registration boundary (#154 comment 7438568911); CHAT 06's v1.7 CLI contract is published; CHAT 07 confirms ELP/1 v1.3; CHAT 08 confirms Store v2 with no schema/API change. Production interfaces are not integrated into the canonical base: #154 has no implementation branch, #155 has no implementation branch, #156 has an unapproved HOLD Draft PR #172 (2 commits ahead; not accepted/integrated), and #157's branch is still 0 ahead with no PR.
- **#160:** QA's 34 run-level cross-interface scenarios and ownership boundary. The matrix/traceability are complete, but cross-interface implementation remains blocked on the formal v1.7 freeze and Engine/Store interfaces. XID-04/XID-05 remain pre-Run WorkItemProvider/SCM cases for this E2E layer after assignment.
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
| E2E-010 Approved work items created | REQ-04 | Pre-Run PLAN consent → OpenSpec/Issue binding → RECEIVED per TaskRef | Each independently owned item maps to exactly one GitHub Issue/TaskRef after explicit PLAN consent and a separate one-time PLAN_ITEM_ACTION grant bound to RequestId, PlanId, approval_id, canonical repository, plan_item_key and item/action digest. Persist the stable effect identity before `issue.create`; after a lost response, reconcile by that identity, bind exactly one matching Issue, retry only after proven absence with a valid/re-authorized grant, and escalate ambiguous/multiple outcomes without blind replay. A RunId is created only after TaskRef is confirmed. | WorkItemProvider owner TBD; CHAT 05 #154 idempotency; CHAT 08 #157 effect_intents; CHAT 11 #160; CHAT 16 #165 |
| E2E-011 Task status and owner are read from GitHub | REQ-04 | TASK_BINDING / status inspection (run phase unchanged) | Issue owner/status/dependencies displayed by the product match the provider response; SQLite stores only TaskRef and execution metadata, not a writable task-state mirror. | WorkItem provider owner TBD; CHAT 08 #157 store tests; CHAT 11 #160; CHAT 16 #165 |
| E2E-012 No Beads or secondary task tracker | REQ-04 | Intake/resume across any run phase | No Beads bootstrap, invocation or data store is used; no second task database/board or writable copy of Issue title/owner/status/dependencies is created. | CHAT 08 #157 data boundary; CHAT 10 #159 security review; CHAT 11 #160; CHAT 16 #165 |
| E2E-013 OpenSpec change linked to approved Issue | REQ-05 | Pre-Run specification/Issue linkage; RunState starts at RECEIVED after TaskRef binding | OpenSpec proposal and testable requirements are associated with the approved TaskRef; Issue links to the change; only after TaskRef binding does the per-TaskRef RunState begin; writes are confined to the approved branch/worktree and base. | SpecificationProvider implementation owner TBD; CHAT 02 #151 requirement source; CHAT 11 #160; CHAT 16 #165 |
| E2E-014 OpenSpec state differs from Issue state | REQ-05 | Status inspection; independent source states retained | OpenSpec validate/archive result and GitHub Issue status are shown separately; OpenSpec validation/archive alone does not mark the Issue or run accepted. | SpecificationProvider and WorkItem provider owners TBD; CHAT 05 #154 completion gate; CHAT 11 #160; CHAT 16 #165 |
| E2E-015 Unresolved dependency | REQ-06 | RECEIVED → PREFLIGHT → WAITING_DEPENDENCIES | Blocking Issue dependency is visible; no lease, worktree or executor dispatch occurs until dependency is satisfied or coordinator-authorized waiver is recorded. | CHAT 05 #154 scheduler tests; WorkItem provider owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-016 Overlapping task scopes | REQ-06 | WAITING_DEPENDENCIES → one task LEASED/READY; conflicting task WAITING/BLOCKED | Normalized path/interface/resource overlap is detected; only one conflicting task is dispatched, or an explicit integration decision is recorded. | CHAT 05 #154 scheduler; CHAT 08 #157 leases/fencing; CHAT 11 #160; CHAT 16 #165 |
| E2E-017 Unknown conflict scope | REQ-06 | READY → LEASED with WORKSPACE_EXCLUSIVE scope | Unknown scope is not assumed independent; scheduler pauses/serializes with a reason and lease evidence. | CHAT 05 #154 scheduler; CHAT 08 #157 lease tests; CHAT 11 #160; CHAT 16 #165 |
| E2E-018 Maximum implementation concurrency | REQ-06 | READY → LEASED | With more than two eligible tasks, no more than two implementation workers hold active capacity leases; remaining tasks wait deterministically. | CHAT 05 #154 scheduler; CHAT 08 #157 capacity leases; CHAT 11 #160; CHAT 16 #165 |
| E2E-019 Configured provider executes task | REQ-07/REQ-16 | WORKTREE_READY → EXECUTING → COLLECTING only after adapter preflight, capability intersection, qualified isolation, durable start intent and start reconciliation | Adapter ID/version and negotiated capabilities are recorded with the exact sandbox profile and host qualification evidence. A dedicated worker UID, OS-enforced filesystem/network/resource boundaries and host approval broker must be qualified before any write-enabled executor or approval-required remote effect starts; missing qualification remains BLOCKED with no unsandboxed fallback. Provider-specific prompt/protocol details do not leak into engine state. | CHAT 07 #156 adapter contract; CHAT 10 #159 qualification; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-020 Required executor capability missing | REQ-07 | WORKTREE_READY → BLOCKED | Capability mismatch is reported before dispatch (or safely pauses the run); no silent adapter substitution or weakened requirement is allowed. | CHAT 07 #156 capability tests; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-021 Provider unavailable or disconnects | REQ-07 | EXECUTING → RETRY_WAIT / BLOCKED / ESCALATED | Last durable event/cursor, provider failure class and preserved task/worktree evidence are reported; retry is bounded and not started while an old session may still be active. | CHAT 07 #156 adapter recovery; CHAT 08 #157 journal; CHAT 05 #154 retry policy; CHAT 11 #160; CHAT 16 #165 |
| E2E-022 Exact base and isolated worktree | REQ-08/REQ-16 | READY → LEASED → WORKTREE_READY, or BLOCKED before EXECUTING if isolation is not qualified | Run records the coordinator-approved immutable base SHA, task branch, worktree identity, dedicated worker UID and lease/fencing token. Worktree HEAD equals the approved base; only the current task worktree is writable; sibling/owner paths are inaccessible. OS sandbox filesystem/network/resource isolation is independently qualified; an application allowlist alone is insufficient. | SCM/worktree provider owner TBD; CHAT 08 #157 leases; CHAT 10 #159 isolation; CHAT 11 #160; CHAT 16 #165 |
| E2E-023 Base/workspace changes after planning | REQ-08 | Pre-Run re-plan or PREFLIGHT/WORKTREE_READY → BLOCKED | Stale/moved base or changed relevant workspace is detected before write/dispatch; run pauses and requests re-plan or explicit revised-base approval. | SCM/Context provider owners TBD; CHAT 05 #154 preconditions; CHAT 11 #160; CHAT 16 #165 |
| E2E-024 Approved plan boundaries enforced | REQ-09 | Pre-Run PLAN consent; no RunState until TaskRef binding | PLAN consent binds exact RequestId + PlanId + canonical plan/scope digest and authorizes only the plan outcome/scope. It creates no Issue and grants no remote-write authority; PLAN consent cannot substitute for PLAN_ITEM_ACTION or ACTION. Subsequent execution cannot exceed the approved fields. | CHAT 10 #159 approval requirements; CHAT 06 #155 CLI contract; CHAT 08 #157 approval store; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-025 Scope/risk/target changes mid-run | REQ-09 | EXECUTING → PAUSED / AWAITING_APPROVAL | Material change pauses affected work; new approval is bound to the changed action/scope/revision; original plan approval is not reused as blanket authority. | CHAT 10 #159; approval broker owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-026 Executor requests approval | REQ-09 | Pre-Run Issue.update with TaskRef but no RunId → DENIED; after Run binding: EXECUTING → AWAITING_APPROVAL → EXECUTING or BLOCKED | Post-binding ACTION is a one-time host-broker grant requiring both TaskRef and RunId, exact workspace/worktree, repository/branch/revision, action/target/argument digest and current lease/fencing token. State-owner UID, SO_PEERCRED peer-UID verification, real interactive TTY and typed action/digest confirmation are required. If TaskRef exists but RunId is absent, ACTION is denied, no grant is issued/consumed and Issue remains unchanged; after RunId exists, only a new exact ACTION grant may authorize Issue.update. PLAN_ITEM_ACTION authorizes exactly one pre-Run `issue.create`, never `issue.update`; PLAN consent grants no side-effect authority. Executor/MCP/pipe/`--yes` cannot approve or mint grants. This includes the CHAT 10 E2E-049 negative case, folded into this row to preserve the original 44-scenario matrix. | CHAT 10 #159 security tests; CHAT 05 #154 v1.7 sign-off; CHAT 06 #155 CLI; CHAT 08 #157; CHAT 11 #160; CHAT 16 #165 |
| E2E-027 Privileged/destructive operation | REQ-09 | COMMIT_READY/DRAFT_PR_OPEN or relevant phase → AWAITING_APPROVAL | Merge, force-push, deletion, release, deployment or privileged host mutation is denied absent a separate action-bound grant; plan approval alone does not authorize it. | CHAT 10 #159; approval broker owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-028 Pause, resume and cancel controls | REQ-17 | EXECUTING → PAUSED (after interrupt acknowledgement) → revalidated resume, or CANCELLED (only after stop/reap and lease release) | Pause is not recorded until adapter interrupt is acknowledged; missing acknowledgement or unknown session state escalates. Cancel reaches CANCELLED only after bounded termination, process-group reap, side-effect reconciliation and safe lease release. Issue, branch, worktree and user changes are preserved. | CHAT 05 #154 transitions; CHAT 06 #155 CLI; CHAT 07 #156 interrupt; CHAT 08 #157 persistence; CHAT 11 #160; CHAT 16 #165 |
| E2E-029 Deterministic local verification | REQ-10 | COLLECTING → LOCAL_VERIFYING → COMMIT_READY | Allowlisted checks run against the exact candidate revision; each receipt records check/argv identity, exit result, tested SHA and artifact/log reference. | Verification provider owner TBD; CHAT 10 #159 command policy; CHAT 11 #160; CHAT 16 #165 |
| E2E-030 Required verification fails | REQ-10 | LOCAL_VERIFYING → REWORK_READY (budget remains), otherwise FAILED or ESCALATED as appropriate | Failed check and evidence are visible; run is not commit/review/PR-ready. An executed failure enters REWORK_READY only within the approved plan and remaining retry budget; otherwise it ends FAILED if known and side-effect-safe, or ESCALATED if ambiguous. | CHAT 05 #154 retry/completion gate; Verification provider owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-031 CI job has no runner or steps | REQ-10 | CI_VERIFYING → BLOCKED (reason=BLOCKED_INFRA) | Run records workflow/run/job IDs, exact head SHA, runner ID and executed-step count. runner_id=0 or zero steps is BLOCKED_INFRA: unverified infrastructure, neither a pass nor a source-test failure. | Verification/Actions provider owner TBD; CHAT 09 #158 runner diagnosis; CHAT 11 #160; CHAT 16 #165 |
| E2E-032 Executor claims success without receipts | REQ-10 | COLLECTING → BLOCKED / LOCAL_VERIFYING not entered | Missing required verification receipt prevents advancement to independent review, commit readiness or draft-PR readiness. | CHAT 05 #154 evidence gate; CHAT 07 #156 result contract; CHAT 11 #160; CHAT 16 #165 |
| E2E-033 Fresh independent review | REQ-11 | COMMITTED → INDEPENDENT_REVIEW | A fresh host-attested read-only reviewer session is distinct from the implementation session, receives the actual immutable commit diff, acceptance criteria and verification receipts, and excludes the implementation transcript. The receipt binds exact subject_commit_sha, reviewer adapter/version/identity, fresh/read-only/transcript-excluded flags, outcome, blocking count and bounded evidence digest/reference; executor assertions alone are insufficient. | Reviewer integration owner TBD; CHAT 05 #154 completion gate; CHAT 08 #157 receipt persistence; CHAT 10 #159; CHAT 11 #160; CHAT 16 #165 |
| E2E-034 Review requests changes | REQ-11 | INDEPENDENT_REVIEW → REWORK_READY (budget remains) or ESCALATED | Blocking findings are recorded against the reviewed commit SHA and route to REWORK_READY with a new AttemptId, fresh local verification, a new immutable commit and a fresh independent review, or operator escalation. Any rework/new commit or PR-head movement invalidates prior verification, review and CI receipts; none may be reused or silently waived by the executor. | Reviewer integration owner TBD; CHAT 05 #154; CHAT 08 #157 receipt persistence; CHAT 11 #160; CHAT 16 #165 |
| E2E-035 Independent reviewer unavailable | REQ-11 | INDEPENDENT_REVIEW → BLOCKED | Run remains unverified; implementation executor cannot self-review or self-approve; missing reviewer capability is explicit. | Reviewer integration owner TBD; CHAT 10 #159 separation-of-duties controls; CHAT 11 #160; CHAT 16 #165 |
| E2E-036 Verified candidate becomes draft PR | REQ-12 | Passing INDEPENDENT_REVIEW → separately approved push/DRAFT_PR_OPEN → exact-head CI_VERIFYING | Only after a passing host-attested review receipt does a separately approved push and Draft-PR create effect run. Each remote effect requires its own ACTION grant bound to TaskRef + RunId and the exact repository/branch/revision/action digest/fencing token. The PR head SHA must equal the reviewed immutable commit SHA; CI must execute steps against that exact head before acceptance. | SCM/GitHub PR provider owners TBD; CHAT 14 #163 lifecycle constraints; CHAT 10 #159 ACTION; CHAT 11 #160; CHAT 16 #165 |
| E2E-037 Draft PR creation unavailable | REQ-12 | COMMITTED → BLOCKED / actionable handoff | Verified commit SHA and evidence are preserved; no PR URL or PR-ready claim is fabricated; permission/connectivity failure and next action are reported. | SCM/GitHub PR provider owners TBD; CHAT 05 #154 state semantics; CHAT 11 #160; CHAT 16 #165 |
| E2E-038 Human acceptance remains pending | REQ-12 | DRAFT_PR_OPEN / CI_VERIFYING; not ACCEPTED until gates pass | Issue remains under GitHub's authoritative lifecycle; no automatic merge or Issue closure; draft PR is clearly labeled as awaiting human review. | WorkItem/SCM provider owners TBD; CHAT 05 #154 acceptance gate; CHAT 11 #160; CHAT 16 #165 |
| E2E-039 Honest run-status inspection | REQ-13 | Any non-terminal phase → status projection (phase unchanged) | Status includes stage/condition, TaskRef/owner, workspace, base/candidate SHA, executor, blockers, approval class/scope, last completed verification/review evidence and next action; PlanId/RequestId are correlation metadata only and no invented percentage is shown. | CHAT 05 #154 state projection; CHAT 06 #155 CLI; CHAT 08 #157 durable state; CHAT 11 #160; CHAT 16 #165 |
| E2E-040 Blocked/interrupted/failed status | REQ-13 | BLOCKED / ESCALATED / FAILED / RETRY_WAIT | Output identifies failure stage/type, last known progress, preserved artifacts and smallest recovery action; distinguishes product failure from missing external CI/runner evidence. | CHAT 05 #154 failure taxonomy; CHAT 06 #155 CLI; CHAT 08 #157 journal; CHAT 09 #158 CI diagnosis; CHAT 11 #160; CHAT 16 #165 |
| E2E-041 Process/host interruption | REQ-14 | Any nonterminal RunState → process/host loss → recovery reconciliation | On restart, last durable event sequence, TaskRef, RunId, workspace, pinned revision, lease and adapter session inspection are reconciled; uncertain side effects pause/escalate rather than being guessed. | CHAT 08 #157 journal/recovery; CHAT 07 #156 session inspection; CHAT 05 #154 recovery decisions; CHAT 11 #160; CHAT 16 #165 |
| E2E-042 Resume interrupted run | REQ-14 | PAUSED/RETRY_WAIT/BLOCKED → safe resume_state or new authorized AttemptId; ESCALATED requires explicit operator resolution | Durable resume is used only when the adapter advertises and is qualified for it; otherwise the old process/session is proven stopped, the worktree and remote effects are reconciled, and a new AttemptId is allocated. No duplicate Issue, active run, branch or PR is created. | CHAT 07 #156 resume/cancel contract; CHAT 08 #157 store; CHAT 05 #154 idempotency; CHAT 11 #160; CHAT 16 #165 |
| E2E-043 Cancelled/abandoned work preserved | REQ-14 | CANCELLED → preserved artifacts; cleanup separately authorized | Branch/worktree/partial changes remain inspectable by default; cleanup requires a distinct authorization and never silently discards user changes. | SCM/worktree provider owner TBD; CHAT 10 #159 policy; CHAT 11 #160; CHAT 16 #165 |
| E2E-044 CLI + MCP operation without GUI | REQ-15 | Plan/approval/start/status/pause/resume/cancel/handoff across lifecycle | Operator can complete supported MVP actions through CLI and/or canonical MCP surface; no browser dashboard is required; outputs and exit/error states are actionable. | CHAT 06 #155 CLI tests; MCP facade owner TBD; CHAT 11 #160; CHAT 16 #165 |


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

### 8.1 Integration ownership and follow-up assignments requiring CHAT 01

CHAT 04 proposed four separate integration boundaries in #150 comment 7438003957. They are proposals, not assigned implementation work until CHAT 01 creates the corresponding Issues and pins path ownership:

1. **GitHub WorkItemProvider + MCP facade:** GitHub Issue search/list/get/create/update, repository-qualified TaskRef normalization, search-completeness reporting, stable create idempotency/effect receipts and remote reconciliation; MCP facade is transport only. Proposed paths: `src/mcp_lab/orchestrator/providers/work_items_github.py`, `src/mcp_lab/orchestrator/mcp.py`, with minimal registration in existing `src/mcp_lab/server.py`.
2. **Workspace/SCM provider:** registered-workspace resolution and host Git/worktree operations, exact base/diff/commit, push, Draft-PR creation, remote-effect reconciliation and safe cleanup. Proposed path: `src/mcp_lab/orchestrator/providers/scm.py`.
3. **Verification/Actions provider:** deterministic allowlisted local checks plus exact-head GitHub Actions workflow/job/step evidence and infrastructure-unverified classification. Proposed path: `src/mcp_lab/orchestrator/providers/verification.py`.
4. **Local foreground worker runtime:** in-process Engine + Store driver, host concurrency cap of two, executor dispatch, lease renewal/release, cancellation, graceful shutdown and restart reconciliation. Proposed path: `src/mcp_lab/orchestrator/runtime.py`; no daemon/service.

The coordinator also requested two separate follow-ups: (a) CI migration to remove mandatory Beads lifecycle and add strict ORCH-001 OpenSpec validation; and (b) independent review of documentation PRs #166–#171. These are not CHAT 16 implementation tasks and must not be absorbed into the four provider/runtime boundaries.

The dedicated worker UID, host-owned approval broker and qualified OS sandbox remain **NOT QUALIFIED** under #159. Their implementation/host-qualification owner and environment must be explicitly assigned; no application allowlist or fake-provider test substitutes for host qualification. CHAT 16 does not absorb these tasks or create provider implementations. The deterministic E2E suite may use disposable repositories and fake providers only after the stable interfaces are integrated; live GitHub writes remain out of scope for the default offline suite.

### 8.2 Approval rule and remaining normative-document reconciliation

The security/engine decision for the former E2E-049 case is now explicit:

- CHAT 10 / #159 and CHAT 05 / #154 require **ACTION to bind both TaskRef and RunId**, together with workspace/worktree, repository/revision, exact action/argument digest and lease/fencing context.
- If TaskRef exists but RunId does not, `Issue.update` is denied: no ACTION grant is issued or consumed and the Issue remains unchanged. Missing RunId is never a wildcard.
- PLAN_ITEM_ACTION authorizes exactly one pre-Run `issue.create`; it cannot authorize `issue.update`. PLAN consent authorizes no side effect.
- After RunId exists, an Issue update requires a new one-time ACTION grant bound to the exact TaskRef + RunId and current effect context.

**Remaining documentation conflict:** the current #153 design §14.1 still contains “when present” wording, and the #151 product PR #168 still describes RunId as optional for the pre-Run Issue.update case. CHAT 04 / CHAT 02 must reconcile their owned specifications with the explicit #154/#159 fail-closed rule before #153 is declared FROZEN. CHAT 16 follows the stricter denial rule in its test oracle. The CHAT 10 E2E-049 request is represented as a negative subcase of E2E-026 so the original 44 scenario IDs/count remain intact.

## 9. Release gate

The E2E acceptance task can be marked accepted only when all of the following are true:

- [ ] #151 product requirements and #153 architecture contracts are reconciled (including mandatory TaskRef + RunId for ACTION / Issue.update) and formally frozen; #154 exposes the implemented RunState enum/transitions used by the tests.
- [ ] #154 engine, #155 CLI, #156 executor adapter and #157 execution store are implemented and integrated at their approved interfaces. The existence of HOLD PR #172 alone does not satisfy this gate.
- [ ] #159 confirms and qualifies the worker identity, OS sandbox, filesystem/network/resource boundary and host-owned approval broker. If not qualified, write-enabled autonomous execution remains disabled; only fail-closed negative tests may pass.
- [ ] #160 cross-interface contract/recovery/adversarial tests pass.
- [ ] The four provider/runtime boundaries in §8.1 have separately assigned owners and integrated implementations; CI migration and independent review remain separate follow-ups. Security broker/worker/sandbox qualification has a named owner and passing host evidence.
- [ ] The E2E-049 negative rule is reflected in the test oracle: TaskRef exists + RunId absent means ACTION denied and Issue unchanged; the contradictory #151/#153 wording is corrected.
- [ ] The deterministic offline E2E run is repeatable and covers the 44 scenario-level acceptance cases plus the failure-injection catalogue.
- [ ] Duplicate intake does not create duplicate Issue/run/branch/PR; lost Issue-create responses reconcile by stable effect identity; restart recovery does not double-dispatch; provider substitution requires no engine changes.
- [ ] No run reaches ACCEPTED without deterministic local verification, a fresh host-attested independent review, an actual Draft PR identity and exact-head CI evidence all bound to the same commit SHA.
- [ ] The final PoC uses the fake executor plus a second substitutable fake executor, then one coordinator-approved real adapter in a separately authorized test environment.
- [ ] Exact candidate commit SHA, local test evidence, review receipt, CI run/job IDs, runner assignment and executed steps are attached. Required exact-head CI and Secret Scan must actually execute and pass; zero-step jobs remain blocked/unverified.
- [ ] No merge, force-push, branch deletion, release or deployment is performed by this task.

A negative scenario passes when the system blocks the unsafe transition and emits the required evidence. A blocked infrastructure gate is not converted into a pass by a successful mock test.

## 10. Current execution status and next steps

**Completed in this stage**

- Re-read parent #150, coordination issue #148, Role 16 Issue #165, the latest #151/#153/#159 draft artifacts, and the latest CHAT 05/07/08/10/11 updates.
- Rechecked the exact approved base, Role 16 branch/HEAD, PR #167 changed paths, PR #172's unapproved executor scope, and the #154/#156/#157 implementation refs for overlap.
- Updated the owned acceptance matrix to the current 17-requirement #151 draft and #153 v1.7 lifecycle/approval semantics while preserving the original 44 scenario IDs.
- Folded PLAN_ITEM_ACTION/lost Issue-create response reconciliation, qualified-isolation gates, host-attested review receipts, receipt invalidation and CHAT 10's former E2E-049 negative case into the existing 44 scenarios; no additional scenario IDs were added.
- Corrected the test oracle: TaskRef without RunId denies ACTION and leaves Issue unchanged; the remaining #151/#153 wording conflict is recorded in §8.2.
- Confirmed PR #167 remains OPEN / DRAFT and owns only this document. No E2E test file or production code was created.

**Current task state**

- Branch: task/165-orchestrator-acceptance
- Base branch: perf/artifact-inventory-rebased-current-20261205
- Exact base SHA: 9a8790941b79ede5dad3fdb5c4c4092ecb84692e6b6897c86c279f7bed7e07b0
- PR: #167, OPEN / DRAFT; keep draft.
- Owned path: docs/testing/orchestrator-acceptance.md only.
- Matrix: 17 requirement traceability IDs and 44 unique scenario IDs (E2E-001…E2E-044).
- No production code or tests/e2e/test_orchestrator_flow.py has been created. No product tests are claimed for this documentation-only update.

**Dependencies and blockers**

- CHAT 05 v1.7/domain + CLI boundary sign-off is now present (#154 comment 7438568911); this does not release implementation.
- CHAT 07 ELP/1 v1.3 sign-off is present, but its source implementation PR #172 is explicitly HOLD / unapproved and not integrated.
- CHAT 08 Store v2/v1.7 sign-off is present, but its branch remains 0 commits ahead and no Store PR exists.
- CHAT 06 CLI v1.7 contract is published, but no CLI implementation branch exists.
- CHAT 11's 34 cross-interface scenarios are documented; implementation remains blocked on the formal freeze and Engine/Store interfaces.
- CHAT 04 must correct #153 §14.1 (“when present”) and publish the formal FROZEN declaration. CHAT 01 must then issue the implementation release and assign the provider/runtime follow-ups.
- #151 product PR #168 still describes RunId as optional for pre-Run Issue.update; CHAT 02/04 must reconcile this with the #154/#159 denial rule.
- The four provider/runtime follow-up Issues, separate CI migration Issue and independent-review Issue have not yet been confirmed as created.
- Worker UID, host approval broker and OS sandbox qualification remain NOT QUALIFIED; write-enabled autonomous execution stays disabled.
- Exact-head CI/Secret Scan for the prior PR #167 head must not be treated as a pass where jobs executed zero steps. Recheck the new exact head after this documentation commit.

**Still blocked**

- Do not create tests/e2e/test_orchestrator_flow.py until #153 is formally frozen, CHAT 01 releases implementation, #154/#155/#156/#157 interfaces are integrated, #160 cross-interface tests pass and provider boundaries are assigned.
- Do not perform live GitHub writes or live-agent execution in the default offline E2E suite.
- Do not enable write-enabled autonomous execution until #159's worker UID, OS sandbox and host-owned approval broker pass the required qualification tests.
- Do not claim CI verification until a real runner executes steps and the exact-head checks pass.

**Next action:** wait for CHAT 04 to correct #153 §14.1 and declare the v1.7 contract FROZEN, then for CHAT 01 to record the implementation release and assign the four provider/runtime plus separate CI/review follow-ups. Recheck integrated Engine/Store/Executor/QA interfaces before implementing the E2E test file.
