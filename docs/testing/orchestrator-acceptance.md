# MCP Lab Development Orchestrator — end-to-end acceptance matrix

**Task:** CHAT 16 / GitHub Issue #165  
**Program:** ORCH-001 / parent Issue #150  
**Status:** Acceptance plan only. The E2E test implementation and execution are blocked on the integration gates listed below.  
**Scope owner:** CHAT 16 owns this document and, after the interfaces are integrated, only tests/e2e/test_orchestrator_flow.py.

## 1. Purpose and acceptance boundary

This matrix defines observable evidence that the Development Orchestrator works as one product from a user request to a verified, independently reviewed GitHub draft PR. It complements (and does not duplicate) CHAT 11's component/cross-interface contract suite.

A scenario passes only when the expected state and evidence are observed for the same request, TaskRef, RunId, candidate revision and (where applicable) PR head. Executor prose, a claimed percentage, an unassigned CI job, or a zero-step workflow is not evidence of success.

The MVP delivery outcome is a **draft PR ready for human review**. Merge, auto-merge, release and deployment are outside the workflow and require separate operator authorization.

## 2. Source of truth and design constraints

This matrix is derived from:

- #151, CHAT 02 product-requirements draft (published in the Issue discussion; its requirements do not yet have stable IDs).
- #153, CHAT 04 architecture v1.0 review draft and its duplicate-detection erratum (published in the Issue discussion; final engine enum/contracts remain subject to freeze).
- #150, coordinator decisions and program acceptance rules.
- #163, Git/base/branch/PR lifecycle reconciliation.
- #159, security requirements and the coordinator's explicit fail-closed security gate.
- #160, QA/test ownership and cross-interface test boundary.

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

The product draft in #151 names requirements but does not assign stable identifiers. The IDs below are local traceability IDs for this matrix; they do not claim to be canonical OpenSpec requirement IDs.

| ID | #151 requirement |
|---|---|
| REQ-01 | Workspace-scoped request intake |
| REQ-02 | Duplicate work is surfaced before task creation |
| REQ-03 | Clarification and plan preview |
| REQ-04 | GitHub Issues is the sole task authority |
| REQ-05 | OpenSpec owns the approved specification |
| REQ-06 | Dependency and conflict-aware scheduling |
| REQ-07 | Provider-neutral execution experience |
| REQ-08 | Exact revision and isolated task execution |
| REQ-09 | Explicit operator approvals and controls |
| REQ-10 | Deterministic verification before review readiness |
| REQ-11 | Fresh independent review |
| REQ-12 | Draft PR is the MVP delivery outcome |
| REQ-13 | Honest progress and status reporting |
| REQ-14 | Recoverable and idempotent execution |
| REQ-15 | CLI and MCP are sufficient for MVP |

### 3.3 Proposed run phases from #153

The following labels are copied from the #153 architecture review draft to make the scenarios readable. They are **provisional** until CHAT 05 (#154) publishes the final state enum and transition table. This matrix does not independently redefine the engine contract.

~~~text
RECEIVED -> PREFLIGHT -> DEDUPLICATING -> PLANNING
 -> AWAITING_PLAN_APPROVAL -> SPEC_PREPARATION -> TASK_BINDING
 -> WAITING_DEPENDENCIES -> READY -> LEASED -> WORKTREE_READY
 -> EXECUTING -> COLLECTING -> LOCAL_VERIFYING
 -> INDEPENDENT_REVIEW -> COMMIT_READY -> COMMITTED
 -> DRAFT_PR_OPEN -> CI_VERIFYING -> ACCEPTED
~~~

Proposed wait/escalation states: PAUSED, AWAITING_APPROVAL, RETRY_WAIT, BLOCKED, ESCALATED. Proposed terminal states: CANCELLED, FAILED, ACCEPTED.

A scenario may finish in a wait/block state and still pass its negative acceptance test. For example, a zero-step CI job passes the **fail-closed behavior test** only when the run is marked unverified/blocked; it never passes the CI verification gate.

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

No test in the default offline suite may create a real GitHub Issue, push a branch, open a real PR, or call a paid agent. Any later live-provider qualification is a separate, explicitly approved run.

## 5. End-to-end scenario matrix

Each row is a future acceptance case for tests/e2e/test_orchestrator_flow.py. Owner-test references identify the lower-level suite or contract that must supply evidence; CHAT 16 owns the final E2E orchestration only after all gates are met.

| Scenario | Requirement | Expected phase/state path (provisional) | Required observable evidence / pass condition | Owner tests / evidence source |
|---|---|---|---|---|
| E2E-001 Registered workspace intake | REQ-01 | RECEIVED → PREFLIGHT → DEDUPLICATING | Selected registered workspace ID, canonical root/repository identity, exact HEAD and clean/dirty condition are recorded and shown before planning. | Workspace/Context provider owner TBD; CHAT 11 #160 cross-interface; CHAT 16 #165 E2E |
| E2E-002 Unknown or unverifiable workspace | REQ-01 | RECEIVED → PREFLIGHT → BLOCKED | Intake stops before GitHub task creation or executor dispatch; no host-wide scan or silent workspace substitution; actionable operator error is recorded. | CHAT 10 #159 security requirements; workspace/MCP facade implementation owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-003 Likely duplicate found | REQ-02 | DEDUPLICATING → AWAITING_PLAN_APPROVAL or BLOCKED | Candidate Issue plus relevant open PR/branch, owner, status, changed paths/base/head and match provenance/confidence are shown; no second Issue or dispatch occurs before operator choice. | WorkItem/GitHub provider and SCM provider owners TBD; CHAT 05 #154 duplicate-decision contract; CHAT 11 #160; CHAT 16 #165 |
| E2E-004 Reuse existing task | REQ-02 | DEDUPLICATING → TASK_BINDING | Existing Issue number remains TaskRef/Task ID; owner, status, scope and history are unchanged; no create-Issue call is made. | WorkItem provider owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-005 No duplicate found | REQ-02 | DEDUPLICATING → PLANNING → AWAITING_PLAN_APPROVAL | Search completion evidence is recorded; a plan is presented; no TaskRef is created and no executor starts before explicit plan approval. | WorkItem provider owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-006 Duplicate source unavailable/incomplete | REQ-02 | DEDUPLICATING → BLOCKED | Provider/search error and incomplete-source status are visible; system does not claim uniqueness and does not create or dispatch new work. | WorkItem/SCM provider owners TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-007 Essential information missing | REQ-03 | PLANNING (clarification hold; final state label pending #154) | Operator receives a focused clarification request for missing outcome/workspace/scope/acceptance information; no guessed requirement, Issue or dispatch is produced. | CHAT 05 #154 planning/state tests; CHAT 06 #155 CLI tests; CHAT 11 #160; CHAT 16 #165 |
| E2E-008 Plan preview and approval | REQ-03 | PLANNING → AWAITING_PLAN_APPROVAL | Preview includes outcome, scope/non-goals, acceptance criteria, one owner per work item, dependencies, conflicts, risks, workspace/revision and verification plan; approve/revise/reject choices are explicit. | CHAT 05 #154; CHAT 06 #155; CHAT 11 #160; CHAT 16 #165 |
| E2E-009 Plan revised or rejected | REQ-03 | AWAITING_PLAN_APPROVAL → PLANNING (revise) or no TaskRef/dispatch (reject) | Revision returns to preview; rejection leaves no unapproved Issue, branch, worktree or executor. Exact rejection terminal representation is to be frozen by CHAT 05 #154. | CHAT 05 #154 transition tests; CHAT 06 #155; CHAT 11 #160; CHAT 16 #165 |
| E2E-010 Approved work items created | REQ-04 | AWAITING_PLAN_APPROVAL → SPEC_PREPARATION → TASK_BINDING | Each independently owned item maps to exactly one GitHub Issue number; each has one accountable owner, bounded scope, acceptance criteria, dependencies and OpenSpec/PR links. | WorkItem provider owner TBD; CHAT 05 #154 idempotency; CHAT 11 #160; CHAT 16 #165 |
| E2E-011 Task status and owner are read from GitHub | REQ-04 | TASK_BINDING / status inspection (run phase unchanged) | Issue owner/status/dependencies displayed by the product match the provider response; SQLite stores only TaskRef and execution metadata, not a writable task-state mirror. | WorkItem provider owner TBD; CHAT 08 #157 store tests; CHAT 11 #160; CHAT 16 #165 |
| E2E-012 No Beads or secondary task tracker | REQ-04 | Intake/resume across any run phase | No Beads bootstrap, invocation or data store is used; no second task database/board or writable copy of Issue title/owner/status/dependencies is created. | CHAT 08 #157 data boundary; CHAT 10 #159 security review; CHAT 11 #160; CHAT 16 #165 |
| E2E-013 OpenSpec change linked to approved Issue | REQ-05 | SPEC_PREPARATION → TASK_BINDING | OpenSpec proposal and testable requirements are associated with the approved TaskRef; Issue links to the change; writes are confined to the approved branch/worktree and base. | SpecificationProvider implementation owner TBD; CHAT 02 #151 requirement source; CHAT 11 #160; CHAT 16 #165 |
| E2E-014 OpenSpec state differs from Issue state | REQ-05 | Status inspection; independent source states retained | OpenSpec validate/archive result and GitHub Issue status are shown separately; OpenSpec validation/archive alone does not mark the Issue or run accepted. | SpecificationProvider and WorkItem provider owners TBD; CHAT 05 #154 completion gate; CHAT 11 #160; CHAT 16 #165 |
| E2E-015 Unresolved dependency | REQ-06 | TASK_BINDING → WAITING_DEPENDENCIES / BLOCKED | Blocking Issue dependency is visible; no lease, worktree or executor dispatch occurs until dependency is satisfied or coordinator-authorized waiver is recorded. | CHAT 05 #154 scheduler tests; WorkItem provider owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-016 Overlapping task scopes | REQ-06 | WAITING_DEPENDENCIES → one task LEASED/READY; conflicting task WAITING/BLOCKED | Normalized path/interface/resource overlap is detected; only one conflicting task is dispatched, or an explicit integration decision is recorded. | CHAT 05 #154 scheduler; CHAT 08 #157 leases/fencing; CHAT 11 #160; CHAT 16 #165 |
| E2E-017 Unknown conflict scope | REQ-06 | WAITING_DEPENDENCIES → BLOCKED / exclusive workspace lease | Unknown scope is not assumed independent; scheduler pauses/serializes with a reason and lease evidence. | CHAT 05 #154 scheduler; CHAT 08 #157 lease tests; CHAT 11 #160; CHAT 16 #165 |
| E2E-018 Maximum implementation concurrency | REQ-06 | READY → LEASED | With more than two eligible tasks, no more than two implementation workers hold active capacity leases; remaining tasks wait deterministically. | CHAT 05 #154 scheduler; CHAT 08 #157 capacity leases; CHAT 11 #160; CHAT 16 #165 |
| E2E-019 Configured provider executes task | REQ-07 | READY → LEASED → WORKTREE_READY → EXECUTING → COLLECTING | Adapter ID/version and negotiated capabilities are recorded; normalized start/events/result are associated with TaskRef/RunId; provider-specific prompt/protocol details do not leak into engine state. | CHAT 07 #156 adapter contract; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-020 Required executor capability missing | REQ-07 | PREFLIGHT/READY → BLOCKED | Capability mismatch is reported before dispatch (or safely pauses the run); no silent adapter substitution or weakened requirement is allowed. | CHAT 07 #156 capability tests; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-021 Provider unavailable or disconnects | REQ-07 | EXECUTING → RETRY_WAIT / BLOCKED / ESCALATED | Last durable event/cursor, provider failure class and preserved task/worktree evidence are reported; retry is bounded and not started while an old session may still be active. | CHAT 07 #156 adapter recovery; CHAT 08 #157 journal; CHAT 05 #154 retry policy; CHAT 11 #160; CHAT 16 #165 |
| E2E-022 Exact base and isolated worktree | REQ-08 | READY → LEASED → WORKTREE_READY | Run records approved immutable base SHA, task branch, worktree identity and lease/fencing token; worktree HEAD equals the approved base; no sibling workspace is writable. | SCM/worktree provider owner TBD; CHAT 08 #157 leases; CHAT 10 #159 isolation; CHAT 11 #160; CHAT 16 #165 |
| E2E-023 Base/workspace changes after planning | REQ-08 | PREFLIGHT/WORKTREE_READY → BLOCKED or PLANNING | Stale/moved base or changed relevant workspace is detected before write/dispatch; run pauses and requests re-plan or explicit revised-base approval. | SCM/Context provider owners TBD; CHAT 05 #154 preconditions; CHAT 11 #160; CHAT 16 #165 |
| E2E-024 Approved plan boundaries enforced | REQ-09 | AWAITING_PLAN_APPROVAL → SPEC_PREPARATION / READY | Approval receipt binds outcome, scope, owner, workspace, base SHA, verification expectations and permitted actions; subsequent execution cannot exceed those fields. | CHAT 10 #159 approval requirements; approval broker implementation owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-025 Scope/risk/target changes mid-run | REQ-09 | EXECUTING → PAUSED / AWAITING_APPROVAL | Material change pauses affected work; new approval is bound to the changed action/scope/revision; original plan approval is not reused as blanket authority. | CHAT 10 #159; approval broker owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-026 Executor requests approval | REQ-09 | EXECUTING → AWAITING_APPROVAL → EXECUTING or BLOCKED | Operator sees action, target, reason and risk; host broker verifies operator identity and exact grant; executor/MCP event cannot approve itself or mint a grant. | CHAT 10 #159 security tests; approval broker owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-027 Privileged/destructive operation | REQ-09 | COMMIT_READY/DRAFT_PR_OPEN or relevant phase → AWAITING_APPROVAL | Merge, force-push, deletion, release, deployment or privileged host mutation is denied absent a separate action-bound grant; plan approval alone does not authorize it. | CHAT 10 #159; approval broker owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-028 Pause, resume and cancel controls | REQ-09 | EXECUTING → PAUSED → EXECUTING, or CANCELLED | Operator action is reflected in run status and linked TaskRef; cancellation stops execution but preserves Issue, branch, worktree and user changes. | CHAT 05 #154 transitions; CHAT 06 #155 CLI; CHAT 07 #156 interrupt; CHAT 08 #157 persistence; CHAT 11 #160; CHAT 16 #165 |
| E2E-029 Deterministic local verification | REQ-10 | COLLECTING → LOCAL_VERIFYING → INDEPENDENT_REVIEW | Allowlisted checks run against the exact candidate revision; each receipt records check/argv identity, exit result, tested SHA and artifact/log reference. | Verification provider owner TBD; CHAT 10 #159 command policy; CHAT 11 #160; CHAT 16 #165 |
| E2E-030 Required verification fails | REQ-10 | LOCAL_VERIFYING → RETRY_WAIT / BLOCKED / ESCALATED | Failed check and evidence are visible; run is not review-ready; correction/retry is bounded by the approved plan and retry budget. | CHAT 05 #154 retry/completion gate; Verification provider owner TBD; CHAT 11 #160; CHAT 16 #165 |
| E2E-031 CI job has no runner or steps | REQ-10 | CI_VERIFYING → BLOCKED (CI_UNVERIFIED) | Run records workflow/run/job IDs, runner assignment and executed-step count; zero steps/no runner is unverified infrastructure, neither pass nor source-test failure. | Verification/Actions provider owner TBD; CHAT 09 #158 runner diagnosis; CHAT 11 #160; CHAT 16 #165 |
| E2E-032 Executor claims success without receipts | REQ-10 | COLLECTING → BLOCKED / LOCAL_VERIFYING not entered | Missing required verification receipt prevents advancement to independent review, commit readiness or draft-PR readiness. | CHAT 05 #154 evidence gate; CHAT 07 #156 result contract; CHAT 11 #160; CHAT 16 #165 |
| E2E-033 Fresh independent review | REQ-11 | LOCAL_VERIFYING → INDEPENDENT_REVIEW → COMMIT_READY | Review uses a new read-only session ID, actual diff, acceptance criteria and verification receipts; review result is tied to exact candidate SHA; implementation transcript is not reused. | Reviewer integration owner TBD; CHAT 05 #154 completion gate; CHAT 11 #160; CHAT 16 #165 |
| E2E-034 Review requests changes | REQ-11 | INDEPENDENT_REVIEW → RETRY_WAIT/EXECUTING or ESCALATED | Blocking finding is recorded against the reviewed SHA and routes to bounded correction/re-verification or operator escalation; it cannot be silently waived by executor. | Reviewer integration owner TBD; CHAT 05 #154; CHAT 11 #160; CHAT 16 #165 |
| E2E-035 Independent reviewer unavailable | REQ-11 | INDEPENDENT_REVIEW → BLOCKED | Run remains unverified; implementation executor cannot self-review or self-approve; missing reviewer capability is explicit. | Reviewer integration owner TBD; CHAT 10 #159 separation-of-duties controls; CHAT 11 #160; CHAT 16 #165 |
| E2E-036 Verified candidate becomes draft PR | REQ-12 | COMMIT_READY → COMMITTED → DRAFT_PR_OPEN → CI_VERIFYING | Draft PR exists and links Task ID/OpenSpec; title/body identify scope, acceptance, base/head SHA, checks actually run, review result, limitations and risks. | SCM/GitHub PR provider owners TBD; CHAT 14 #163 lifecycle constraints; CHAT 11 #160; CHAT 16 #165 |
| E2E-037 Draft PR creation unavailable | REQ-12 | COMMITTED → BLOCKED / actionable handoff | Verified commit SHA and evidence are preserved; no PR URL or PR-ready claim is fabricated; permission/connectivity failure and next action are reported. | SCM/GitHub PR provider owners TBD; CHAT 05 #154 state semantics; CHAT 11 #160; CHAT 16 #165 |
| E2E-038 Human acceptance remains pending | REQ-12 | DRAFT_PR_OPEN / CI_VERIFYING; not ACCEPTED until gates pass | Issue remains under GitHub's authoritative lifecycle; no automatic merge or Issue closure; draft PR is clearly labeled as awaiting human review. | WorkItem/SCM provider owners TBD; CHAT 05 #154 acceptance gate; CHAT 11 #160; CHAT 16 #165 |
| E2E-039 Honest run-status inspection | REQ-13 | Any non-terminal phase → status projection (phase unchanged) | Status includes stage/condition, TaskRef/owner, workspace, base/candidate SHA, executor, blockers, approvals, last completed verification/review evidence and next action; no invented percentage. | CHAT 05 #154 state projection; CHAT 06 #155 CLI; CHAT 08 #157 durable state; CHAT 11 #160; CHAT 16 #165 |
| E2E-040 Blocked/interrupted/failed status | REQ-13 | BLOCKED / ESCALATED / FAILED / RETRY_WAIT | Output identifies failure stage/type, last known progress, preserved artifacts and smallest recovery action; distinguishes product failure from missing external CI/runner evidence. | CHAT 05 #154 failure taxonomy; CHAT 06 #155 CLI; CHAT 08 #157 journal; CHAT 09 #158 CI diagnosis; CHAT 11 #160; CHAT 16 #165 |
| E2E-041 Process/host interruption | REQ-14 | EXECUTING → process loss → recovery inspection (phase reconciliation) | On restart, last durable event sequence, TaskRef, RunId, workspace, pinned revision, lease and adapter session inspection are reconciled; uncertain side effects pause/escalate rather than being guessed. | CHAT 08 #157 journal/recovery; CHAT 07 #156 session inspection; CHAT 05 #154 recovery decisions; CHAT 11 #160; CHAT 16 #165 |
| E2E-042 Resume interrupted run | REQ-14 | PAUSED/RETRY_WAIT/BLOCKED → resumed phase or new authorized AttemptId | Durable resume is used only when adapter capability supports it; otherwise old session is proven stopped before a new attempt; no duplicate Issue, active branch or PR is created. | CHAT 07 #156 resume/cancel contract; CHAT 08 #157 store; CHAT 05 #154 idempotency; CHAT 11 #160; CHAT 16 #165 |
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
| CI runner missing / zero steps | CI collection | CI_UNVERIFIED/BLOCKED, never PASS |
| Reviewer unavailable/self-review attempt | Independent review | Block; implementation executor cannot approve itself |
| Draft PR API unavailable | PR creation | Preserve verified commit and provide handoff; do not claim PR exists |
| Crash/restart with no durable adapter resume | Recovery | Prove old session stopped before a new attempt; otherwise pause/escalate |

## 7. Evidence receipt required for every E2E run

The E2E runner must emit a machine-readable receipt (JSON or equivalent structured artifact) with at least:

- Test run ID, scenario IDs, requirement IDs and pass/fail/blocked outcome.
- RequestId, PlanId, TaskRef (repository + Issue number), RunId and AttemptId.
- Registered workspace ID, canonical repository identity, worktree identity and exact base/candidate SHA.
- Branch name, lease ID and fencing token where applicable.
- Executor adapter ID/version, declared and negotiated capabilities, session handle reference (opaque; no secrets), event cursor and last durable event sequence.
- Approval request/grant reference, action, argument digest, expiry and authenticated approver identity where applicable; never store the grant secret or credential.
- OpenSpec change reference and strict validation result where applicable.
- Verification check IDs/commands, exit codes, tested SHA, timestamps and artifact/log references.
- Independent reviewer session identity, reviewed SHA, outcome and findings.
- Draft PR URL/number, base SHA and head SHA if a PR was actually created.
- CI workflow/run/job IDs, exact head SHA, runner ID, executed-step count and conclusion.
- Failure classification, retry count, preserved artifact locations and next operator action.

Evidence must be append-only or otherwise tamper-evident according to the final #157 store contract. Secrets, access tokens, private keys, unrestricted transcripts and unredacted sensitive environment values must not appear in receipts.

## 8. Ownership and integration dependencies

| Area | Current owner / issue | What this matrix expects | Status / caveat |
|---|---|---|---|
| Product workflow requirements | CHAT 02 / #151 | Observable scenarios and non-goals | Draft available in Issue discussion; not yet a committed repository artifact |
| Architecture and proposed states | CHAT 04 / #153 | Provider ports, lifecycle, evidence gates and state vocabulary | v1.0 review draft available; final freeze still requires dependency reconciliation |
| Deterministic engine | CHAT 05 / #154 | Legal transitions, scheduler, retries, idempotency and completion evidence | Implementation blocked on approved contracts/base and interface coordination |
| CLI | CHAT 06 / #155 | Operator plan/status/control surface | Implementation blocked on stable contracts/base |
| Executor adapter | CHAT 07 / #156 | Generic long-running session contract, fake adapter and generic CLI adapter | Implementation blocked on architecture/base |
| Execution store | CHAT 08 / #157 | Separate execution-only SQLite journal, leases and receipts | Implementation blocked on architecture/base and coordination with #154 |
| Runner/hosted CI diagnosis | CHAT 09 / #158 | Distinguish runner allocation from test failures | Diagnostic task; does not itself implement the Verification/Actions provider |
| Security requirements | CHAT 10 / #159 | Threat model, worker UID, OS sandbox and owner-only approval rules | Security confirmation/qualification is a hard gate for write-enabled autonomous execution |
| Cross-interface QA | CHAT 11 / #160 | Deterministic offline contract/recovery/adversarial tests under tests/orchestrator/ | Test implementation waits for #153/#154/#156/#157 contracts |
| Git/base lifecycle | CHAT 14 / #163 | Exact SHA, branch/worktree/PR safety contract | Reconciliation/lifecycle constraints only; not ownership of a new SCM provider implementation |
| E2E acceptance | CHAT 16 / #165 | This matrix and later tests/e2e/test_orchestrator_flow.py | Matrix may proceed; E2E implementation/execution remains blocked |

### 8.1 Provider/runtime ownership gaps requiring CHAT 01 assignment

The #153 architecture draft explicitly identifies these implementation boundaries as not yet owned by a worker Issue:

1. GitHub Issues WorkItemProvider and GitHub PR/Actions provider.
2. Git/worktree Workspace/SCM provider.
3. Host-side approval broker, dedicated worker identity and qualified OS sandbox.
4. MCP facade integration and restriction of agent-callable workspace registration.
5. Local foreground worker runtime/orchestration driver.
6. OpenSpec and Codebase Memory provider integration wrappers, where implementation work is required.
7. Independent reviewer/session integration and exact-head VerificationProvider wiring.

CHAT 16 does not absorb these tasks. The coordinator must create bounded Issues or explicitly amend an existing assignment before implementation. The E2E matrix may use fakes for deterministic coverage until those providers are delivered.

## 9. Release gate

The E2E acceptance task can be marked accepted only when all of the following are true:

- [ ] #151 product requirements and #153 architecture contracts are reconciled/frozen; #154 publishes the final transition enum used by the tests.
- [ ] #154 engine, #155 CLI, #156 executor adapter and #157 execution store are integrated at their approved interfaces.
- [ ] #159 confirms and qualifies the worker identity, OS sandbox and host-owned approval broker. If not qualified, write-enabled autonomous execution remains disabled and the full write-enabled E2E gate is blocked.
- [ ] #160 cross-interface contract/recovery/adversarial tests pass.
- [ ] The currently unassigned provider/runtime issues in §8.1 have owners and integrated implementations, or the coordinator records a narrowly scoped test waiver that does not weaken safety invariants.
- [ ] The deterministic offline E2E run is repeatable and covers the scenario matrix and failure catalogue.
- [ ] Duplicate intake does not create duplicate Issue/run/branch/PR; restart recovery does not double-dispatch; provider substitution requires no engine changes.
- [ ] No run reaches ACCEPTED without required local verification, a fresh independent review, an actual draft PR identity and exact-head CI evidence.
- [ ] The final PoC uses the fake executor plus one coordinator-approved real adapter, in a separately authorized test environment.
- [ ] Exact candidate commit SHA, local test evidence, review outcome, CI run/job IDs, runner assignment and executed steps are attached. Required exact-head CI and Secret Scan must actually execute and pass; zero-step jobs remain blocked/unverified.
- [ ] No merge, force-push, branch deletion, release or deployment is performed by this task.

A negative scenario passes when the system blocks the unsafe transition and emits the required evidence. A blocked infrastructure gate is not converted into a pass by a successful mock test.

## 10. Current execution status and next steps

**Completed in this stage**
- Read the latest coordinator instruction on #165 and the coordinator decision in #150.
- Confirmed #151 product requirements and #153 architecture v1.0 review drafts are available in their Issue discussions.
- Rechecked that the owned document and tests/e2e path do not exist on the approved base.
- Confirmed no existing task/165 branch or orchestrator PR was present.
- Created task/165-orchestrator-acceptance from the exact approved SHA.
- Prepared this acceptance matrix; no production code or E2E test implementation is included.

**Still blocked**
- Do not create tests/e2e/test_orchestrator_flow.py until #154/#155/#156/#157/#158/#159/#160 integrations are available and the relevant interfaces are frozen.
- Do not perform live GitHub writes or live-agent execution in the default E2E suite.
- Do not enable write-enabled autonomous execution until #159's security controls are qualified.
- Do not claim CI verification until a real runner executes steps and the exact-head checks pass.
- Provider/runtime ownership gaps in §8.1 require coordinator assignment.

**Next action:** request review of this matrix from CHAT 01/CHAT 04/CHAT 11; revise only this owned document if the requirements/state contracts change. Once the coordinator confirms the integration gate is satisfied, implement the E2E test file in this task's branch and run only the authorized deterministic and approved adapter qualification suites.
