# Proposal: User workflow for the Universal Development Orchestrator

## Why

MCP Lab needs one predictable, operator-controlled path from a natural-language development request to a verified, independently reviewed draft pull request. Without a shared workflow, separate agents can create duplicate tasks, start before dependencies are ready, modify overlapping files, report progress inconsistently, or claim completion without executed evidence.

ORCH-001 adds a provider-neutral deterministic control loop. This change defines the user-visible workflow, approval points, MVP boundary, failure behavior and acceptance conditions. It specifies product behavior; it does not prescribe internal module boundaries or implement the orchestrator.

## Product decisions and authority

- **GitHub Issues is the only task registry.** The GitHub Issue number is the Task ID, qualified by its repository. GitHub owns task identity, owner, dependencies and task status.
- **OpenSpec owns specifications.** Each approved work item links to its OpenSpec change. OpenSpec validity/archive state is distinct from GitHub task status.
- **SQLite stores execution state only.** It may store request/plan/run/attempt identifiers, TaskRef references, execution phase, leases, session handles/cursors, approvals and verification receipts. It must not become a second task tracker or a writable mirror of GitHub Issue fields.
- **Git owns source history; GitHub owns remote collaboration and Actions evidence.**
- **Executors are replaceable.** The workflow must not privilege a model, vendor, agent CLI, prompt syntax, transcript format or transport protocol.
- **Plan approval is pre-binding.** A side-effect-free ephemeral PlanPreview is approved before any TaskRef/RunId exists. RequestId/PlanId are correlation only; there is no local plan/task table. After approval, OpenSpec artifacts and linked GitHub Issues represent the plan. Each RunId is created for exactly one bound TaskRef; one PlanId may correlate multiple RunIds.
- **Plan consent is not an action grant.** PLAN consent approves the exact PlanId + canonical plan/scope digest. A separate, one-time pre-Run `PLAN_ITEM_ACTION` grant authorizes only one `Issue.create` for a plan item and binds RequestId + PlanId + canonical repository + plan_item_key + item/action digest + stable effect identity before TaskRef/RunId exist. Post-binding `ACTION` grants authorize Issue updates, pushes and Draft PR creation: an Issue update requires an exact existing TaskRef and also binds its RunId when one exists, while push/Draft PR actions bind the TaskRef + RunId + workspace/revision + exact action/target/argument digest. Plan consent never authorizes a remote write.
- **BMad Loop informs the workflow as a pattern source, not a runtime dependency.** Adapt its deterministic control loop, bounded work units, verification, independent review, recovery and retry patterns where they fit; do not adopt its BMAD-specific work source, ticket tree, plugin framework or runtime.

## What Changes

- Define workspace-scoped request intake and clarification.
- Search GitHub Issues and relevant open PRs/active branches for duplicate or overlapping work before creating a Task ID.
- Present a bounded, reviewable plan before creating tasks or dispatching execution.
- Create one GitHub Issue per independently owned work item only after plan consent and its distinct pre-Run `PLAN_ITEM_ACTION` grant; link it to its OpenSpec change.
- Respect GitHub dependencies and serialize conflicting work. Limit the MVP to at most two active implementation workers per host.
- Define one provider-neutral execution experience across configured executor adapters.
- Require an approved exact base revision, isolated task workspace and explicit operator approval.
- Keep planning/inspection available when the write-enabled execution security boundary is not qualified; do not fall back to unconfined writes.
- Define pause, resume, cancel, recovery, honest progress reporting, deterministic verification and fresh independent review.
- Define the delivery gates: local verification precedes an immutable commit; a fresh independent read-only review then binds to that exact commit SHA; only after review passes may separately approved host-side push and Draft PR creation occur. Exact-head GitHub Actions verification follows PR creation. Any rework/new commit invalidates the prior review receipt. A Draft PR with CI pending is not yet review-ready.
- Provide the MVP operator workflow through the existing CLI and canonical MCP surface; a web GUI is not required.

## Capabilities

### New Capabilities

- development-orchestration-workflow: User-visible lifecycle from registered-workspace intake and approved planning through coordinated execution, verification, independent review and a human-reviewed Draft PR.

### Modified Capabilities

- None. Existing workspace, OpenSpec, Codebase Memory, MCP and GitHub contracts remain unchanged by this product-requirements task.

## MVP priorities

### P0 — required for the first usable workflow

- One explicitly registered local workspace and one GitHub repository per run.
- Duplicate detection across GitHub Issues and relevant PR/branch work.
- Plan preview and explicit approval before task creation or execution.
- GitHub Issues as the only task authority; OpenSpec for specifications; SQLite for execution state only.
- Dependency/conflict-aware scheduling, one accountable owner per task and a maximum of two active implementation workers per host.
- Provider-neutral executor lifecycle and truthful capability checks.
- Approved immutable base SHA and isolated task worktree.
- Host-qualified write-execution isolation and trusted, action-bound operator approval for pre-Run Issue creation and post-binding remote writes.
- Deterministic local checks, independent review, Draft PR handoff and exact-head CI evidence.
- Pause/resume/cancel, recoverable status, bounded safe retries, explicit escalation and no duplicate remote side effects.

### P1 — later, only when separately justified

- Multiple task-provider backends.
- Multiple repositories in one plan, remote/distributed workers or multi-host scheduling.
- A web GUI/dashboard, dynamic role-team generation or more than two concurrent implementation workers.
- Optional same-session durable resume when a specific adapter supports and proves it. If unavailable, recovery may use a reconciled new attempt; the product must not pretend a process ID is a durable resume handle.

## Explicit Non-goals

- Beads, a second task database, a local task board or an independently writable mirror of GitHub Issues.
- A competing specification engine, code graph/index or agent-methodology framework.
- Adopting BMad Loop as a runtime dependency or copying its BMAD-specific task model.
- A provider-specific orchestration engine (including a Codex-, Claude-, Gemini- or OpenCode-specific core).
- A mandatory ACP, MCP Tasks or other single executor-session protocol.
- A web GUI, remote worker fleet, multi-host scheduling, multi-repository orchestration or multi-tenant operation.
- Automatic merge, issue closure, release, deployment, force-push, branch deletion or privileged host mutation.
- Arbitrary shell execution or an unconfined write-enabled fallback when the required isolation profile is unavailable.
- Treating executor self-attestation, process exit alone, an unassigned CI job or a zero-step workflow as verification.

## Delivery and status contract

1. The operator approves a bounded PlanPreview before task creation or execution. Consent is bound to the exact PlanId and canonical plan/scope digest; it creates no Issue and is not an action grant.
2. Before each GitHub Issue is created, the trusted host broker requires a one-time pre-Run `PLAN_ITEM_ACTION` grant bound to RequestId, PlanId, canonical repository, deterministic plan_item_key, canonical item/action digest and stable effect/idempotency identity. TaskRef and RunId do not yet exist; without a valid grant, Issue creation remains blocked.
3. MCP Lab reconciles every uncertain Issue-create outcome using the same stable effect identity. Exactly one matching Issue becomes the TaskRef; a retry is allowed only after proven absence and with the same effect identity plus a still-valid/re-authorized grant. Ambiguous or multiple matches are UNKNOWN/ESCALATED and are never blindly replayed.
4. Only after a TaskRef is confirmed is its RunId created. Each TaskRef has exactly one RunId; a PlanId may correlate multiple independently owned TaskRefs/RunIds and is not a local task hierarchy.
5. An approved, unblocked task runs only against its approved workspace, exact base SHA and isolated task worktree.
6. Required deterministic local verification passes for the exact candidate tree before the host creates an immutable commit and verifies the resulting commit/tree identity.
7. A fresh independent read-only reviewer reviews that immutable commit SHA. The host-attested review receipt proves a fresh session distinct from the implementation session, read-only access and no implementation transcript. If those facts cannot be attested, review is invalid. Any rework/new commit invalidates the previous review receipt and requires fresh local verification and review.
8. After TaskRef binding, every Issue update requires its own one-time post-binding `ACTION` grant bound to the exact TaskRef and canonical update arguments; the grant also binds RunId when one exists, and before Run creation RunId may be absent but TaskRef is mandatory. After independent review passes, push and Draft PR creation each require a separate `ACTION` grant bound to TaskRef + RunId + workspace/worktree + repository/branch/revision + exact action/target/argument digest.
9. The Draft PR head must equal the reviewed commit SHA and link the GitHub Task ID/OpenSpec change. After it is opened, MCP Lab collects GitHub Actions evidence for that exact head SHA. A job with no runner or no executed steps is unverified/blocked, not a pass and not a code-test failure.
10. Only after required exact-head CI checks actually execute and pass may the run be described as technically accepted or ready for human review. The PR remains Draft until a human decides otherwise.
11. Merge, issue closure, release and deployment remain separate human-authorized actions.

## Impact

- Adds a product-level OpenSpec contract for the user-visible orchestrator workflow.
- Gives the architecture, engine, CLI, executor, store, security, QA and end-to-end work a common observable acceptance target.
- Preserves GitHub Issues, OpenSpec, Git, GitHub Actions and Codebase Memory as their existing authorities.
- Does not change the existing MCP Lab runtime, existing PRs or upstream component implementations.
