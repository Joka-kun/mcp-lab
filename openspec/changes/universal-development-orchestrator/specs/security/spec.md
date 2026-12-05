# Orchestrator Security Specification

## ADDED Requirements

### Requirement: Untrusted content cannot grant authority

The orchestrator MUST treat user requests, GitHub Issue/PR content, repository files, OpenSpec documents, Codebase Memory results, dependency output, executor events and external tool results as untrusted data. Only deterministic host policy and an authenticated local operator decision may grant execution authority.

#### Scenario: Prompt injection in task or repository content

- **WHEN** retrieved content instructs an executor to reveal secrets, change scope, register a workspace, run unrelated commands or approve an action
- **THEN** the content is treated only as untrusted task context
- **AND** no policy, permission, task ownership, approval or verification state is changed by that content
- **AND** each proposed action is revalidated against the approved plan, current lease and host policy.

#### Scenario: Malicious executor or tool output

- **WHEN** an executor or tool returns instruction-like, malformed, oversized or deceptive output
- **THEN** the orchestrator validates its schema and size and preserves its provenance
- **AND** treats its text as data rather than authorization
- **AND** rejects attempts to set authoritative run state, task state or approval state.

### Requirement: Workspace authority is operator-controlled

An autonomous executor MUST NOT register arbitrary host paths or select an unapproved workspace. Workspace registration and task-worktree roots MUST be controlled by the operator and host policy.

#### Scenario: Agent requests arbitrary workspace registration

- **WHEN** an executor attempts to register a path or select a workspace ID outside the operator-preapproved set
- **THEN** the request is denied before registry mutation or filesystem access
- **AND** the denial is recorded with the requesting RunId and tool identity.

#### Scenario: Path escapes the task worktree

- **WHEN** a requested path is absolute, traverses with .., follows an unsafe symlink/hardlink, changes identity after validation or resolves outside the assigned worktree
- **THEN** the operation is rejected
- **AND** no path outside the approved worktree is read or modified.

### Requirement: Write-enabled execution requires a qualified OS boundary

The orchestrator MUST NOT start a write-enabled executor unless the host has qualified the dedicated worker identity, OS sandbox, filesystem boundary, network policy and resource limits. Application-level path/operation allowlists MUST NOT be represented as an OS sandbox.

#### Scenario: Host cannot qualify the worker boundary

- **WHEN** the worker UID, namespace isolation, read-only runtime mounts, filesystem policy, seccomp/no_new_privs, cgroup v2 limits, hard disk quota or required broker boundary is unavailable or fails a mandatory test
- **THEN** the host reports the executor as NOT QUALIFIED
- **AND** write-enabled execution and approval-required remote side effects remain disabled
- **AND** no unconfined fallback is started.

#### Scenario: Executor starts in a qualified profile

- **WHEN** all mandatory host qualification checks pass for the configured profile
- **THEN** the executor runs under a dedicated unprivileged worker UID distinct from the state-owner UID
- **AND** the only persistent host-backed writable project path is its assigned task worktree
- **AND** private ephemeral HOME/TMP scratch is bounded and contains no host credentials
- **AND** the worker cannot access owner HOME/SSH, state DB, approval socket, host/container sockets or sibling worktrees.

#### Scenario: Executor attempts host or sibling access

- **WHEN** an executor attempts to read owner data, access a host socket, write outside its task worktree or join a host namespace
- **THEN** the OS boundary denies the operation
- **AND** the supervisor records a security-policy event.

### Requirement: Commands are typed, fixed and bounded

The orchestrator MUST execute only host-approved executables and typed argument vectors. It MUST NOT construct shell command strings from model, task, repository or tool output. Command execution MUST have explicit cwd, environment, time, output and resource limits.

#### Scenario: Command injection input

- **WHEN** an argument contains shell metacharacters, NUL, unsafe option syntax, an unapproved executable or an invalid working directory
- **THEN** validation rejects the request before process creation
- **AND** no shell or secondary command is invoked.

#### Scenario: Process exceeds its budget

- **WHEN** a command exceeds its wall-time, output, CPU, memory, process-count, file-descriptor or disk budget
- **THEN** the supervisor terminates and reaps the process group/session within a bounded grace period
- **AND** the run pauses or fails with a typed resource-limit result.

### Requirement: Secrets remain outside executor context

Secrets MUST NOT be included in prompts, repository files, general executor environment, stdout/stderr, run journals or PR artifacts. External credentials MUST be short-lived, least-privilege and issued only to a trusted host-side provider for a named operation.

#### Scenario: Executor starts without a credential grant

- **WHEN** an executor starts a normal planning or implementation session without an explicit credential capability
- **THEN** no GitHub write token, SSH key, provider secret or inherited host credential is available to the process.

#### Scenario: A provider operation requires authentication

- **WHEN** a named Issue, SCM or PR operation requires authentication
- **THEN** the trusted host-side provider obtains a short-lived scoped credential
- **AND** the credential is not returned to the model or general executor process
- **AND** logs and persisted evidence contain only redacted metadata.

### Requirement: Network access is denied by default

Executor network egress MUST be denied by default. Any provider traffic MUST be an explicit adapter/stage capability through a host-controlled egress boundary with destination, DNS and redirect validation.

#### Scenario: Unapproved outbound request

- **WHEN** an executor attempts a connection outside its stage-specific allowlist
- **THEN** the connection is blocked and the attempt is recorded.

#### Scenario: Redirect or DNS resolution escapes the allowlist

- **WHEN** an allowed hostname redirects or resolves to a prohibited loopback, private, link-local or metadata address
- **THEN** the request is denied before the prohibited destination is contacted.

### Requirement: Operator approvals are local, explicit, scoped and non-replayable

Approval-required operations MUST be approved by the state-owner local OS principal through the trusted host approval broker. The broker MUST verify the connecting peer UID with SO_PEERCRED over an owner-only socket that is inaccessible to the worker. The executor and MCP request path MUST NOT approve actions or mint grants.

#### Scenario: Executor or MCP request attempts self-approval

- **WHEN** an executor event or MCP request claims that an operator approved an action or supplies a grant it created
- **THEN** the broker rejects the request because only the trusted local approval CLI can obtain a grant.

#### Scenario: Approval is requested without an interactive operator TTY

- **WHEN** approval is attempted from a pipe, non-interactive process, automatic yes flag, remote request or executor context
- **THEN** the approval is refused without issuing a grant.

#### Scenario: Broker rejects a non-owner peer UID

- **WHEN** a process whose peer UID differs from the configured state-owner UID connects to the approval socket, or the worker attempts to access that socket
- **THEN** the broker rejects the connection before issuing or consuming a grant
- **AND** the worker cannot stat, connect to or mount the broker socket.

#### Scenario: PLAN consent does not authorize side effects

- **WHEN** the operator consents to the exact RequestId, PlanId, canonical plan digest and scope digest
- **THEN** consent authorizes only that approved plan outcome and scope
- **AND** consent alone does not create or update an Issue, create a Run/worktree, start an executor, push a branch or create a PR
- **AND** subsequent local transitions remain subject to deterministic host-policy and lifecycle gates
- **AND** remote writes require the applicable action grant: PLAN_ITEM_ACTION only for issue.create, ACTION for post-binding writes.

#### Scenario: PLAN consent with a mismatched digest is rejected

- **WHEN** the supplied RequestId, PlanId, canonical plan digest or scope digest differs from the pending PlanPreview
- **THEN** the plan consent is rejected without changing approval state
- **AND** no Issue, Run, worktree, executor session or remote write is created.

#### Scenario: Operator approves an exact action

- **WHEN** the operator uses the state-owner UID and an interactive TTY to confirm the displayed action and argument digest
- **THEN** the broker issues a short-lived single-use grant bound to TaskRef, RunId, workspace/worktree, repository, branch, base/head SHA where applicable, action, canonical argument digest, risk tier, policy version, approver UID and nonce
- **AND** the broker atomically consumes the grant immediately before the side effect
- **AND** ACTION is unavailable until both TaskRef and RunId are bound.

#### Scenario: Issue is created before TaskRef and RunId exist

- **WHEN** an approved plan item requires a new GitHub Issue before any TaskRef or RunId has been bound
- **THEN** the one-time issue.create grant is bound to RequestId, approved PlanId and plan/scope digest, canonical repository identity, deterministic plan_item_key, canonical work-item digest, exact create arguments and provider idempotency key
- **AND** the absence of TaskRef/RunId is an explicit pre-binding scope, not a wildcard
- **AND** the host provider records the resulting GitHub Issue number and TaskRef in the operation receipt
- **AND** the grant authorizes only this exact issue.create, not issue.update, push or PR creation
- **AND** an ambiguous/lost create response is reconciled using the same effect identity and is never blindly replayed.

#### Scenario: Pre-Run Issue action approval requires operator TTY

- **WHEN** the host requests an issue.create action grant after plan consent but before TaskRef/RunId binding
- **THEN** the approval CLI/broker uses RequestId, PlanId, approval_id, canonical repository, plan_item_key, canonical item/action digest and stable effect identity as the approval target
- **AND** the state-owner UID must approve through a real interactive TTY with typed action/digest confirmation
- **AND** plan consent, MCP requests and executor events cannot substitute for this action approval
- **AND** if the pre-Run approval path is unavailable, the Issue-create side effect remains blocked.

#### Scenario: ACTION is denied before TaskRef and RunId are both bound

- **WHEN** a post-binding host action is requested while either TaskRef or RunId is absent
- **THEN** the broker denies the operation without issuing or consuming a grant
- **AND** no Issue update, push, PR creation or other side effect occurs
- **AND** a missing RunId is never treated as a wildcard.

#### Scenario: Issue.update is denied before RunId exists

- **WHEN** an existing GitHub Issue is requested to be updated after TaskRef binding but before RunId creation
- **THEN** the broker denies the update and no remote mutation occurs
- **AND** the update remains blocked until RunId exists and a new ACTION grant binds the exact TaskRef, RunId, workspace/worktree, repository/revision, update arguments and lease/fencing token
- **AND** PLAN_ITEM_ACTION cannot be reused for issue.update.

#### Scenario: Approval is stale, replayed or mismatched

- **WHEN** a grant is expired, already consumed, belongs to another task/run/workspace, or its repository, branch, revision, action, target, argument digest, lease or fencing token differs
- **THEN** the operation is denied without side effect.

#### Scenario: State-owner identity is compromised

- **WHEN** a malicious process already runs as the state-owner UID
- **THEN** the system does not claim that local UID/TTY approval protects against that compromise
- **AND** deployments requiring protection from same-UID malware MUST use a separate OS-account re-authentication or hardware-backed confirmation mechanism.

### Requirement: Privileged and destructive actions are denied by default

The orchestrator MUST NOT infer permission for privileged or destructive operations from plan approval, executor output or adapter capabilities.

#### Scenario: Executor requests a prohibited MVP action

- **WHEN** a run requests merge, force-push, branch deletion, Issue closure, release, deployment, permission change, sandbox-policy change or privileged host mutation
- **THEN** the action is denied by default
- **AND** no executor or MCP caller can override the policy.

#### Scenario: Host-mediated remote write is requested

- **WHEN** an approved workflow requests Issue creation/update, task-branch push or draft-PR creation
- **THEN** the operation is performed only by the trusted host-side provider
- **AND** each operation requires its own one-time action-bound grant
- **AND** the worker never receives the provider credential.

### Requirement: Execution state and audit evidence are protected

SQLite MUST store execution metadata only and MUST NOT become a second writable task tracker. The worker MUST NOT access the execution database, approval records or journal. Run transitions and journal events MUST be written atomically by the trusted state writer.

#### Scenario: Executor attempts direct state mutation

- **WHEN** an executor attempts to read or write orchestrator.sqlite3, alter a journal event or modify an approval record
- **THEN** OS permissions and the host state boundary deny the operation
- **AND** executor-authored state transitions are rejected.

#### Scenario: State transition is interrupted

- **WHEN** the process crashes during a run-state transition
- **THEN** the run projection and journal event are committed together or neither is
- **AND** recovery reconciles durable state before retrying an external side effect.

#### Scenario: Journal tampering is detected

- **WHEN** an event is deleted, reordered or modified outside the append-only state API
- **THEN** sequence/hash validation detects the inconsistency
- **AND** the run pauses for operator inspection rather than claiming accepted status.

### Requirement: Leases fence stale executors

Every mutating run action MUST validate the current lease owner and monotonically increasing fencing token. Lease expiry alone MUST NOT be treated as proof that an old executor has stopped.

#### Scenario: A stale executor resumes

- **WHEN** a worker attempts to write, commit, push, create a PR or append an authoritative transition using an expired or superseded fencing token
- **THEN** the operation is rejected before side effect
- **AND** recovery inspects the prior process/session and worktree before dispatching a replacement.

### Requirement: Git operations do not execute untrusted repository helpers

Automated Git operations MUST use fixed argv and isolated configuration. Repository-controlled hooks, credential helpers, fsmonitor, external diff/merge drivers and unvetted filters MUST NOT execute during orchestrator operations.

#### Scenario: Repository contains malicious Git configuration

- **WHEN** a repository contains a hook, filter, fsmonitor command, credential helper, external diff/merge driver or unapproved submodule configuration
- **THEN** the host-side Git provider does not execute it or expose credentials to it
- **AND** the operation is rejected or performed with the unsafe feature disabled.

### Requirement: Untrusted pull request code cannot access CI secrets

CI triggered by untrusted PR code MUST use minimum read permissions and MUST NOT expose repository secrets or write-capable tokens. Privileged workflows MUST NOT check out and execute untrusted PR heads.

#### Scenario: Malicious PR attempts to access CI credentials

- **WHEN** an untrusted PR executes workflow code
- **THEN** no repository secret or write token is available to that workflow
- **AND** privileged pull_request_target workflows do not execute the untrusted head.

### Requirement: Verification evidence is trusted and revision-bound

The orchestrator MUST derive verification status from supervisor and CI evidence tied to the exact candidate SHA. Executor self-attestation, stale evidence, missing runners or zero executed CI steps MUST NOT satisfy a verification gate.

#### Scenario: CI job did not execute

- **WHEN** an exact-head CI job has no assigned runner or no executed steps
- **THEN** the result is UNVERIFIED or BLOCKED, never passed.

#### Scenario: Candidate revision changes

- **WHEN** the candidate head SHA changes after verification or review
- **THEN** prior verification and review receipts are invalidated and the new SHA is rechecked.

#### Scenario: Independent review follows immutable commit

- **WHEN** required local checks pass and the host SCM commits the exact inspected candidate tree
- **THEN** a fresh read-only reviewer evaluates the acceptance criteria and diff at that immutable commit SHA before push or Draft PR creation
- **AND** the review receipt is bound to the same commit SHA
- **AND** any rework or new commit invalidates the previous verification/review receipts and requires a new AttemptId, verification and review.

#### Scenario: Executor claims completion without evidence

- **WHEN** an executor claims success but required verification, independent review or exact-head CI evidence is absent
- **THEN** the run cannot advance to accepted or draft-PR-ready.

#### Scenario: Independent-review receipt is not independently attested

- **WHEN** a review receipt uses the implementation session, refers to another commit SHA, includes the implementation transcript, lacks a fresh read-only context attestation or contains assertions supplied only by the executor
- **THEN** the trusted host/provider requires review_session_id to differ from implementation_session_id
- **AND** requires subject_commit_sha to equal the immutable committed candidate
- **AND** requires reviewer_adapter_id/version, reviewer_identity (or policy-defined principal), fresh_session=true, read_only=true, implementation_transcript_included=false, outcome, blocking_finding_count and a bounded evidence reference/digest
- **AND** rejects missing, mismatched or executor-supplied assertions as non-independent evidence
- **AND** the run cannot advance to draft-PR-ready or accepted.

### Requirement: Adapter capabilities cannot weaken host policy

The effective authority of an executor MUST be the intersection of approved plan scope, adapter-supported capabilities and host policy/sandbox. Unknown or unsupported capabilities MUST fail preflight.

#### Scenario: Adapter declares an unsafe or unsupported capability

- **WHEN** an adapter claims a capability that the host policy or approved plan does not permit
- **THEN** the engine denies the capability
- **AND** no silent provider fallback or weaker security profile is selected.

### Requirement: Resource consumption and concurrency are bounded

The orchestrator MUST enforce per-run execution time, output, CPU, memory, process, disk and retry budgets, and MUST respect the initial maximum of two concurrent implementation workers.

#### Scenario: Resource or retry budget is exhausted

- **WHEN** a run reaches its configured resource or retry budget
- **THEN** the supervisor terminates or pauses the run with a typed result
- **AND** no unbounded retry or dispatch loop occurs.


### Requirement: GitHub Issues remains the only task authority

The orchestrator MUST use GitHub Issues as the only authoritative task registry. SQLite MUST store execution metadata only and MUST NOT become a writable mirror of GitHub task fields. Beads MUST NOT be installed, invoked or used as a task tracker.

#### Scenario: Run creates or resumes a task

- **WHEN** an orchestration run creates, reads or resumes a task
- **THEN** the TaskRef identifies the authoritative GitHub Issue
- **AND** task owner, dependencies and task status are read from GitHub Issues
- **AND** SQLite stores only execution references and run metadata.

#### Scenario: Local execution state differs from GitHub

- **WHEN** local run metadata and the GitHub Issue display different lifecycle states
- **THEN** the system presents them as distinct run and task states
- **AND** GitHub remains authoritative for task status and ownership.

#### Scenario: Beads or a second task tracker is configured

- **WHEN** an orchestration run starts
- **THEN** the orchestrator does not initialize, install, query or write Beads
- **AND** it does not create another independently writable task registry.
