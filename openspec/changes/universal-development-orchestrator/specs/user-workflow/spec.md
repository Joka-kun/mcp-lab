# User Workflow Specification

## Purpose

Defines the operator-visible contract for safely taking a development request from a registered workspace through approved planning, coordinated execution, verification, independent review and a Draft pull request ready for human acceptance.

## ADDED Requirements

### Requirement: Workspace-scoped request intake

**Priority:** P0

MCP Lab MUST accept an orchestration request only in the context of one explicitly selected, registered workspace and its GitHub repository.

#### Scenario: Start a request in a registered workspace

- **WHEN** an operator submits a development request for a registered workspace
- **THEN** MCP Lab identifies the selected workspace and repository
- **AND** displays the current repository revision and working-tree condition before planning
- **AND** makes clear which workspace the request can affect

#### Scenario: Workspace is not registered or cannot be verified

- **WHEN** the workspace is unknown, unavailable, ambiguous or fails identity checks
- **THEN** MCP Lab stops intake before task creation or execution
- **AND** explains the required operator action
- **AND** does not scan the host or silently substitute another workspace

### Requirement: Duplicate work is detected before task creation

**Priority:** P0

MCP Lab MUST perform a composed, read-only duplicate check across GitHub Issues and relevant open pull requests/active branches before creating a new Task ID.

#### Scenario: A likely duplicate or overlapping implementation is found

- **WHEN** the request substantially overlaps an existing GitHub Issue or active PR/branch work
- **THEN** MCP Lab presents the candidate, its source, owner, task/PR status and supporting overlap evidence
- **AND** distinguishes an Issue match from a PR/branch or changed-path match
- **AND** asks the operator whether to reuse the existing task, clarify its scope or explicitly authorize separate work
- **AND** does not create a duplicate Issue or start a second implementation automatically

#### Scenario: The operator reuses an existing task

- **WHEN** the operator selects an existing Issue for the request
- **THEN** MCP Lab retains that repository-qualified Issue number as the Task ID
- **AND** preserves the Issue's owner, status, scope and history unless a separate approved update is made
- **AND** does not create another task record

#### Scenario: No duplicate is found

- **WHEN** the duplicate check finds no relevant existing Issue or active PR/branch work
- **THEN** MCP Lab may present a new-work plan
- **AND** still obtains plan approval before creating a task or dispatching execution

#### Scenario: A duplicate-check source is unavailable or incomplete

- **WHEN** GitHub Issue search or PR/branch inspection is unavailable, incomplete or cannot establish the relevant scope
- **THEN** MCP Lab marks duplicate detection as incomplete
- **AND** does not claim that the request is unique
- **AND** does not automatically create or dispatch new work

### Requirement: Clarification and plan preview

**Priority:** P0

MCP Lab MUST turn an intake request into a bounded, reviewable plan before creating tasks or starting implementation.

#### Scenario: Essential request information is missing

- **WHEN** the expected outcome, target workspace, scope or a required acceptance condition is ambiguous
- **THEN** MCP Lab asks for the missing information
- **AND** does not silently invent requirements or begin implementation

#### Scenario: Present a plan for approval

- **WHEN** sufficient information exists to propose the work
- **THEN** the plan preview identifies the expected outcome, in-scope work, explicit non-goals, acceptance criteria, one accountable owner per work item, dependencies, known conflicts, risks, target workspace, exact base revision and verification expectations
- **AND** is side-effect-free and ephemeral until explicit plan approval
- **AND** creates no GitHub Issue, TaskRef, RunId or remote side effect before approval
- **AND** identifies assumptions that still require confirmation
- **AND** offers explicit approve, revise and reject decisions

#### Scenario: The operator revises or rejects a plan

- **WHEN** the operator requests changes or rejects the proposal
- **THEN** MCP Lab updates or abandons the proposal
- **AND** does not create unapproved work items or dispatch implementation

#### Scenario: The plan is approved

- **WHEN** the operator approves the displayed plan and its target workspace/revision
- **THEN** MCP Lab records plan consent bound to that exact outcome/scope
- **AND** may proceed to OpenSpec preparation and GitHub task binding only within those approved boundaries
- **AND** does not treat plan consent as authorization for a remote write

#### Scenario: A plan contains multiple independently owned work items

- **WHEN** an approved plan contains multiple independently owned work items
- **THEN** MCP Lab creates or reuses one GitHub Issue TaskRef per work item
- **AND** creates one RunId only after each individual TaskRef is bound
- **AND** uses PlanId only to correlate the resulting independent runs

#### Scenario: Pre-binding workflow is interrupted

- **WHEN** the request/plan workflow is interrupted before GitHub Issue creation is reconciled to a confirmed TaskRef
- **THEN** MCP Lab does not invent a TaskRef, RunId or AttemptId
- **AND** reconciles the stable remote-effect marker before retrying
- **AND** regenerates the preview and obtains fresh plan consent if the prior approval cannot be verified

### Requirement: GitHub Issues is the sole task authority

**Priority:** P0

MCP Lab MUST use GitHub Issues as the only authoritative task registry for the MVP.

#### Scenario: Create approved work items

- **WHEN** the operator approves a plan containing new independently owned work
- **THEN** each work item is represented by one GitHub Issue
- **AND** the repository-qualified Issue number is its Task ID
- **AND** the Issue records its bounded scope, acceptance criteria, accountable owner, dependencies and links to the relevant OpenSpec change and later PR
- **AND** each work item has exactly one accountable owner before dispatch

#### Scenario: Read task identity, owner, dependencies and status

- **WHEN** MCP Lab displays task identity, ownership, dependencies or task status
- **THEN** it reads those authoritative fields from GitHub Issues
- **AND** uses GitHub's native issue hierarchy/dependency relationships where available
- **AND** does not treat local execution state as an alternative task status or owner

#### Scenario: Recover from an uncertain Issue-creation response

- **WHEN** a GitHub Issue creation request times out or its response is lost
- **THEN** MCP Lab reconciles the result using the same stable effect identity before retrying
- **AND** records exactly one matching Issue as the TaskRef without creating another Issue
- **AND** retries only after absence is proven, using the same effect identity and a still-valid or explicitly re-authorized PLAN_ITEM_ACTION grant
- **AND** marks ambiguous, multiple or unknown matches as UNKNOWN/ESCALATED and never blindly replays the create
- **AND** does not create a RunId until the TaskRef is confirmed

#### Scenario: No secondary task tracker

- **WHEN** MCP Lab creates or resumes an orchestration run
- **THEN** it does not initialize, install, query or write Beads
- **AND** does not create a second task database, task board or independently writable mirror of GitHub Issue title, owner, labels, dependencies or status
- **AND** limits SQLite to execution/run metadata and references to remote Task IDs
- **AND** does not persist a local plan/task table or a second plan DAG; the approved plan is represented by linked OpenSpec artifacts and GitHub Issues

### Requirement: OpenSpec owns approved specifications

**Priority:** P0

MCP Lab MUST associate approved work with OpenSpec change artifacts while keeping task identity and task status in GitHub Issues.

#### Scenario: Record an approved specification

- **WHEN** an approved plan requires a specification change
- **THEN** MCP Lab prepares the corresponding OpenSpec proposal and testable requirements
- **AND** links the OpenSpec change from the GitHub Issue
- **AND** writes only in the approved task branch/worktree at the approved base revision

#### Scenario: Specification lifecycle differs from task lifecycle

- **WHEN** OpenSpec validation/archive state and GitHub Issue task state are displayed together
- **THEN** MCP Lab presents them as separate concepts
- **AND** does not infer that a GitHub Issue is complete merely because an OpenSpec change validates or is archived

### Requirement: Dependency- and conflict-aware scheduling

**Priority:** P0

MCP Lab MUST respect declared GitHub Issue dependencies and avoid concurrent implementation of conflicting work.

#### Scenario: A task has an unresolved blocker

- **WHEN** a task has an unsatisfied blocking GitHub Issue dependency
- **THEN** the task remains visibly blocked or queued
- **AND** no executor is dispatched for it

#### Scenario: Two tasks have overlapping change scope

- **WHEN** two planned tasks overlap on files, interfaces, schemas or another declared exclusive resource
- **THEN** MCP Lab serializes the conflicting work or requests an explicit integration decision
- **AND** does not dispatch both as independent concurrent changes

#### Scenario: Conflict cannot be determined safely

- **WHEN** MCP Lab cannot establish whether two tasks are independent
- **THEN** it holds or serializes the affected work
- **AND** surfaces the uncertainty instead of assuming parallel execution is safe

#### Scenario: Initial worker concurrency limit

- **WHEN** the MVP schedules implementation workers on one host
- **THEN** no more than two coding workers are active concurrently
- **AND** the existence of multiple worker roles does not imply that all roles run concurrently

#### Scenario: A task already has an active run

- **WHEN** another dispatch is requested for a Task ID that already has an active run
- **THEN** MCP Lab reports the existing run
- **AND** does not start a second concurrent run for the same task

### Requirement: Provider-neutral execution experience

**Priority:** P0

MCP Lab MUST provide the same user-visible orchestration lifecycle regardless of the configured executor adapter.

#### Scenario: Start an approved, unblocked task

- **WHEN** an approved task has satisfied dependencies and executor preflight
- **THEN** MCP Lab identifies the configured executor and starts the task within the approved workspace and scope
- **AND** exposes progress, interruption, cancellation and result behavior without requiring provider-specific workflow knowledge

#### Scenario: Executor lacks a required capability

- **WHEN** the selected executor does not support a capability required by the approved plan
- **THEN** MCP Lab reports the missing capability before dispatch or pauses safely
- **AND** does not silently substitute a provider or weaken the approved requirements

#### Scenario: Provider is unavailable

- **WHEN** the executor cannot start, disconnects or becomes unavailable
- **THEN** MCP Lab reports the run as blocked or interrupted with the last known progress
- **AND** preserves the Task ID and recoverable execution evidence

#### Scenario: Provider-specific event or transcript format changes

- **WHEN** an executor emits an unknown or malformed event that cannot be normalized
- **THEN** MCP Lab rejects or quarantines that event
- **AND** does not let provider-specific event text directly change authoritative task/run state

### Requirement: Exact revision and isolated task execution

**Priority:** P0

MCP Lab MUST bind each implementation run to an explicitly approved immutable base revision and an isolated task workspace.

#### Scenario: Prepare an implementation run

- **WHEN** a task is ready for implementation
- **THEN** MCP Lab records the exact approved base commit and task-specific branch/worktree identity before dispatch
- **AND** does not dispatch if the base revision is missing, ambiguous or not approved
- **AND** does not allow one task to write into another task's workspace

#### Scenario: Workspace or base changes after approval

- **WHEN** the selected workspace identity, base revision or relevant working-tree state changes after plan approval
- **THEN** MCP Lab pauses before writing or dispatching against the changed state
- **AND** requests re-planning or explicit approval of the revised target

#### Scenario: Work is cancelled or fails with local changes present

- **WHEN** a run is cancelled, interrupted or fails while its worktree contains changes
- **THEN** MCP Lab preserves the branch, worktree and changes for inspection by default
- **AND** does not silently clean or delete user work

### Requirement: Write-enabled execution requires qualified isolation

**Priority:** P0

MCP Lab MUST NOT start write-enabled autonomous execution unless the host reports that the required worker identity, OS isolation profile and trusted operator-approval boundary have been qualified.

#### Scenario: Write-enabled security boundary is not qualified

- **WHEN** the required worker identity, sandbox or trusted approval channel is unavailable or unqualified
- **THEN** MCP Lab keeps read-only planning and inspection available where safe
- **AND** blocks write-enabled execution
- **AND** explains which qualification gate is missing
- **AND** does not fall back to unconfined execution

#### Scenario: Security boundary is qualified

- **WHEN** the host confirms the required isolation and approval controls are qualified
- **THEN** MCP Lab may offer write-enabled execution subject to the approved plan and action-specific policy
- **AND** does not treat executor self-report as qualification evidence

### Requirement: Explicit operator approvals and controls

**Priority:** P0

MCP Lab MUST make operator decisions explicit and bind each approval to the specific action and scope being approved.

#### Scenario: Approve the plan

- **WHEN** the operator approves a PlanPreview
- **THEN** MCP Lab records consent against the exact PlanId and canonical plan/scope digest
- **AND** records the approved outcome, work items, owners, dependencies, workspace, base revision and acceptance criteria
- **AND** does not treat plan consent as authorization for Issue creation or any other remote side effect

#### Scenario: Pre-Run Issue creation requires a plan-item action grant

- **WHEN** MCP Lab is about to create a GitHub Issue for an approved plan item before TaskRef or RunId exists
- **THEN** it obtains a separate one-time host-broker `PLAN_ITEM_ACTION` grant bound to RequestId, PlanId, canonical repository, deterministic plan_item_key, canonical item/action digest and stable effect/idempotency identity
- **AND** the grant authorizes only `Issue.create` for that exact plan item
- **AND** TaskRef and RunId are absent by design, not treated as wildcards
- **AND** missing, rejected or expired approval blocks Issue creation; plan consent alone is insufficient

#### Scenario: An existing Issue update requires a TaskRef-bound action grant

- **WHEN** MCP Lab must update an existing GitHub Issue after TaskRef binding
- **THEN** it obtains a separate one-time `ACTION` grant bound to the exact existing TaskRef and canonical update arguments
- **AND** the grant also binds the RunId when a Run exists; before Run creation, RunId may be absent but TaskRef remains mandatory and cannot be a wildcard
- **AND** a PLAN_ITEM_ACTION grant cannot authorize the update

#### Scenario: Push and Draft PR creation require Run-bound action grants

- **WHEN** MCP Lab is about to push a branch or create a Draft PR for a bound work item
- **THEN** it obtains a separate one-time `ACTION` grant bound to TaskRef, RunId, workspace/worktree, repository/branch/revision and the exact action/target/argument digest
- **AND** each remote write consumes only its own grant
- **AND** plan consent or a PLAN_ITEM_ACTION grant cannot authorize the write

#### Scenario: Operator approvals use a trusted local channel

- **WHEN** the operator approves PLAN consent, PLAN_ITEM_ACTION or ACTION
- **THEN** the decision is made by the state-owning operator through a real interactive local TTY
- **AND** action grants are verified by the host broker against the caller identity and exact displayed target/action digest, with typed action and digest-prefix confirmation
- **AND** each action grant is single-use and expires according to its displayed policy; plan consent remains bound to its PlanId and digest

#### Scenario: Scope, target or risk changes during execution

- **WHEN** the proposed work materially changes scope, target, base revision, permissions or risk
- **THEN** MCP Lab pauses the affected work and requests renewed plan consent or a new action grant for the changed target
- **AND** does not treat an earlier approval as blanket authorization

#### Scenario: Executor requests an approval

- **WHEN** the executor requests an action or permission unavailable under current policy
- **THEN** MCP Lab shows the requested action, target, reason and relevant risk
- **AND** pauses the affected operation until the trusted operator explicitly approves or rejects it through the required local channel
- **AND** does not allow the executor to approve its own request

#### Scenario: Approval is attempted through an untrusted channel

- **WHEN** an approval decision is submitted through a pipe, `--yes`, a non-interactive session, an agent-callable MCP request or an executor event
- **THEN** MCP Lab rejects the decision
- **AND** leaves the approval pending

#### Scenario: A privileged or destructive action is requested

- **WHEN** a run requests merge, force-push, branch deletion, issue closure, release, deployment or privileged host mutation
- **THEN** MCP Lab requires separate explicit operator authorization for that specific action
- **AND** never treats plan consent or another action grant as permission to perform it automatically

### Requirement: Pause, resume and cancel are explicit

**Priority:** P0

MCP Lab MUST allow an operator to pause, resume or cancel a run without losing its Task ID relationship or silently deleting work.

#### Scenario: Pause a run

- **WHEN** the operator pauses a run
- **THEN** MCP Lab requests adapter interruption and reconciles any in-flight host-side effect
- **AND** reports PAUSED only after adapter acknowledgement/inspection confirms the session is interrupted and the outcome is known
- **AND** reports blocked/escalated rather than PAUSED if interruption or effect outcome cannot be proven

#### Scenario: Resume an interrupted run

- **WHEN** the operator resumes an eligible paused or interrupted run
- **THEN** MCP Lab reconciles the last durable state, executor session and worktree before continuing
- **AND** resumes the same session only if the adapter actually supports durable resume
- **AND** otherwise starts a new authorized attempt only after the previous session is proven stopped and the worktree is reconciled

#### Scenario: Cancel a run

- **WHEN** the operator cancels a run
- **THEN** MCP Lab requests cancellation and reconciles in-flight host-side effects
- **AND** reports terminal CANCELLED only after session stop/reap and safe lease release are proven
- **AND** preserves the GitHub Issue, branch, worktree and user changes
- **AND** does not silently close or delete them

#### Scenario: Cancellation cannot be proven

- **WHEN** the adapter cannot prove the session has stopped/reaped or a host-side effect remains unknown
- **THEN** MCP Lab reports an escalated/unknown condition rather than terminal CANCELLED
- **AND** preserves the worktree and prevents a replacement run or cleanup until reconciliation

### Requirement: Deterministic local verification precedes immutable commit

**Priority:** P0

MCP Lab MUST establish required local verification evidence for the exact candidate tree before the host creates an immutable commit.

#### Scenario: Run the approved local verification plan

- **WHEN** implementation reaches local verification
- **THEN** MCP Lab runs the approved deterministic checks against the exact candidate tree
- **AND** records check identity, command/profile, exit result and tested tree identity

#### Scenario: A required local check fails

- **WHEN** a required local check fails
- **THEN** the candidate is not eligible for commit or independent review
- **AND** the operator sees the failed check, evidence and next action
- **AND** any retry remains bounded by the approved policy

#### Scenario: Executor claims completion without evidence

- **WHEN** an executor reports success but required local verification evidence is absent
- **THEN** MCP Lab keeps the candidate unverified
- **AND** does not advance it to independent review or PR handoff

### Requirement: Fresh independent review gates remote publication

**Priority:** P0

MCP Lab MUST obtain a fresh independent read-only review of the actual diff and acceptance criteria against the immutable commit SHA before remote push and Draft PR creation. The review receipt MUST identify that exact commit SHA.

#### Scenario: Review an immutable committed candidate

- **WHEN** all required local checks pass and the host has created an immutable commit for the inspected candidate tree
- **THEN** MCP Lab obtains a fresh independent read-only review of that exact commit SHA, its diff and the acceptance criteria
- **AND** records the reviewed commit SHA, reviewer outcome and findings
- **AND** accepts the review receipt only when the reviewer session differs from the implementation session, the reviewer context is fresh and read-only, and the implementation transcript is excluded
- **AND** requires the host/provider to attest these facts rather than accepting executor prose

#### Scenario: Review requests changes

- **WHEN** the reviewer identifies a blocking issue or unmet acceptance criterion
- **THEN** the candidate returns to a bounded correction and local-verification cycle or is escalated
- **AND** is not pushed or presented as review-ready

#### Scenario: Review evidence cannot be attested

- **WHEN** the host cannot attest reviewer-session independence, freshness, read-only access, transcript exclusion or exact commit-SHA identity
- **THEN** MCP Lab rejects the review receipt and keeps the run blocked/unverified
- **AND** does not authorize push or Draft PR creation

#### Scenario: A new commit invalidates the prior review

- **WHEN** rework changes the candidate and produces a new commit SHA
- **THEN** MCP Lab invalidates the prior review receipt
- **AND** requires local verification and a fresh independent review for the new commit before remote publication

#### Scenario: Independent review is unavailable

- **WHEN** an independent reviewer or required review capability is unavailable
- **THEN** the run is marked blocked or unverified
- **AND** the implementation executor cannot self-approve its work

### Requirement: Draft PR creation and exact-head CI are separate gates

**Priority:** P0

MCP Lab MUST push and create a Draft PR only after local verification and independent review pass for the same immutable commit SHA; each remote write requires its own action grant. Exact-head GitHub Actions evidence is required before calling the change ready for human review.

#### Scenario: Create a Draft PR after local gates pass

- **WHEN** the exact candidate revision passes required local checks and fresh independent review
- **THEN** MCP Lab obtains separate host-broker grants for push and Draft PR creation
- **AND** creates exactly one Draft PR linked to the GitHub Task ID and OpenSpec change, with its head matching the reviewed commit SHA
- **AND** the PR records exact base/head SHAs, scope, acceptance criteria, checks actually executed, review outcome, limitations and risks
- **AND** the run reports that the Draft PR is open with remote CI pending, not yet technically accepted

#### Scenario: Collect exact-head CI evidence

- **WHEN** the Draft PR exists
- **THEN** MCP Lab collects GitHub Actions run, job and executed-step evidence for the exact current PR head SHA
- **AND** does not reuse a pass from another commit or an earlier head

#### Scenario: PR head moves after review

- **WHEN** the current PR head SHA differs from the independently reviewed commit SHA
- **THEN** MCP Lab invalidates the prior review and exact-head CI receipts
- **AND** does not report the run as ready for human review
- **AND** requires the new head to pass the required verification and independent-review gates

#### Scenario: Exact-head CI checks execute and pass

- **WHEN** all required exact-head CI and security checks have an assigned runner, execute their required steps and pass
- **THEN** MCP Lab may report the run as technically accepted and ready for human review
- **AND** leaves the PR in Draft until a human decides otherwise

#### Scenario: CI job has no runner or executes zero steps

- **WHEN** a required CI job has no assigned runner, no executed steps or no trustworthy execution evidence
- **THEN** MCP Lab marks CI as unverified or infrastructure-blocked
- **AND** does not report a pass or classify the event as a source-code test failure

#### Scenario: An executed CI check fails

- **WHEN** a required CI check executes and fails
- **THEN** MCP Lab reports the actual failure and evidence
- **AND** returns the candidate to bounded correction/re-verification or escalates it
- **AND** does not call it ready for human review

#### Scenario: Draft PR creation is unavailable

- **WHEN** GitHub permissions or connectivity prevent Draft PR creation
- **THEN** MCP Lab reports the verified commit and provides an actionable handoff
- **AND** does not claim that a PR exists

#### Scenario: Human acceptance is pending

- **WHEN** a Draft PR is technically ready for human review
- **THEN** MCP Lab does not automatically merge it, close its Issue, release or deploy

### Requirement: Honest progress and status reporting

**Priority:** P0

MCP Lab MUST report progress using observable workflow stages and evidence, while keeping task, specification and execution states distinct.

#### Scenario: Inspect a running or waiting request

- **WHEN** an operator requests run status
- **THEN** MCP Lab shows the current workflow stage and condition, linked Task ID(s), accountable owner(s), workspace, approved base/candidate revision when available, configured executor, blockers, pending approvals, last completed verification/review evidence and next required action
- **AND** distinguishes GitHub Issue task status from local execution-run status and OpenSpec lifecycle
- **AND** distinguishes pre-binding plan consent from per-action approval requests and grants
- **AND** does not invent a percentage or claim progress without recorded evidence

#### Scenario: Report a blocked or failed run

- **WHEN** a run is blocked, interrupted or failed
- **THEN** MCP Lab identifies the stage, cause, preserved work and smallest actionable recovery step
- **AND** distinguishes product/check failure from missing external infrastructure evidence
- **AND** distinguishes BLOCKED, BLOCKED_INFRA, RETRY_WAIT, ESCALATED and FAILED, showing next eligible time and remaining retry budget when applicable

#### Scenario: Report a Draft PR with pending CI

- **WHEN** a Draft PR has been created but exact-head CI has not completed
- **THEN** MCP Lab reports a distinct Draft-PR/CI-pending condition
- **AND** does not label the run accepted or ready for human review

### Requirement: Recoverable and idempotent orchestration

**Priority:** P0

MCP Lab MUST recover interrupted runs without duplicating authoritative tasks or losing user work.

#### Scenario: Process or host interruption

- **WHEN** the orchestrator or executor stops unexpectedly
- **THEN** MCP Lab identifies the last durable run event and associated Task ID, workspace, worktree and candidate revision
- **AND** reports state that cannot be safely reconciled rather than guessing

#### Scenario: Safe transient failure enters bounded retry wait

- **WHEN** a transient failure is classified as side-effect-safe and the retry budget remains
- **THEN** MCP Lab reports RETRY_WAIT with the next eligible time and remaining retry budget
- **AND** does not dispatch another attempt before the backoff and fresh preconditions are satisfied

#### Scenario: Retry budget is exhausted

- **WHEN** the bounded retry budget is exhausted
- **THEN** MCP Lab escalates the run with the failure and attempt evidence
- **AND** does not continue retrying without an explicit operator decision

#### Scenario: An ambiguous side effect is not retried blindly

- **WHEN** an Issue create/update, push, Draft PR creation or executor start has an unknown outcome
- **THEN** MCP Lab reconciles the stable effect/session identity
- **AND** reports ESCALATED/UNKNOWN if the outcome cannot be proven
- **AND** does not repeat the side effect or start another attempt blindly

#### Scenario: Resume after unexpected interruption

- **WHEN** the operator resumes an eligible interrupted run
- **THEN** MCP Lab resumes or explicitly re-plans from reconciled state
- **AND** does not create a duplicate GitHub Issue, active branch, concurrent run or Draft PR for the same task

#### Scenario: Cleanup is required

- **WHEN** a cancelled or abandoned run leaves a branch, worktree or partial changes
- **THEN** MCP Lab preserves them for inspection by default
- **AND** performs cleanup only under a separately authorized action

### Requirement: CLI and MCP are sufficient for MVP

**Priority:** P0

MCP Lab MUST provide the MVP operator workflow through its existing CLI and canonical MCP client surface without requiring a web GUI.

#### Scenario: Operate the MVP without a GUI

- **WHEN** an operator uses the MVP on a supported local host
- **THEN** the operator can preview, approve, start, inspect, pause, resume, cancel and hand off a run through the CLI and/or canonical MCP surface
- **AND** no browser dashboard is required to complete the workflow

## Acceptance Criteria

1. A request in an unregistered/ambiguous workspace cannot create a task or dispatch execution.
2. Duplicate detection checks GitHub Issues and relevant PR/branch work; incomplete source access is visible and blocks automatic new-task creation.
3. No new Issue is created before exact PlanPreview consent and a distinct item-specific PLAN_ITEM_ACTION grant; no execution starts before plan consent and TaskRef binding; an existing task can be reused without duplication or silent rewriting.
4. Each new independently owned work item maps to one repository-qualified GitHub Issue Task ID and one accountable owner.
5. OpenSpec is linked to the Issue; SQLite stores execution state only and never mirrors authoritative task fields; Beads is not used.
6. An unsatisfied dependency or uncertain conflict prevents dispatch; no more than two coding workers are active per host; one Task ID has at most one active run.
7. The run is pinned to an approved exact base SHA and isolated worktree; a missing or changed base blocks writes.
8. Write-enabled execution is blocked until host isolation and trusted approval controls are qualified; no unconfined fallback exists.
9. Executor capability gaps, approval requests, pause/resume/cancel and provider outages are visible and recover safely.
10. Local verification passes before an immutable commit; a fresh independent review is bound to that exact commit SHA and passes before push/Draft PR creation.
11. The Draft PR is linked to the Task ID and OpenSpec change; Issue updates, push and Draft PR creation each require a separate exact-target ACTION grant; exact-head Actions verification occurs after PR creation.
12. A zero-step/no-runner CI job is unverified/infrastructure-blocked, never a pass; review-ready requires actual exact-head checks to execute and pass.
13. Task status, OpenSpec state and execution-run state are displayed distinctly; progress claims are evidence-backed.
14. Recovery does not create duplicate Issues, concurrent runs, branches or Draft PRs and preserves partial work by default.
15. CLI + MCP complete the MVP operator journey without a GUI.
