# autonomous-chatgpt-developer-agent Specification

## Purpose
Give a connected ChatGPT agent full ownership of the MCP Lab development workflow: it selects a registered workspace, creates and maintains native Beads tasks, authors OpenSpec changes, loads pinned Superpowers skills, safely refreshes Codebase Memory, inspects and patches source, runs every candidate through an isolated Worker and an independent review, and hands the verified result off through confirmed local or GitHub Draft PR publication — recording an exact source receipt at completion — so the operator never has to create tasks, changes or indexes by hand for routine work.

## Requirements

### Requirement: MCP connection profiles preserve one stable tool catalog

MCP Lab MUST advertise the same tool names and schemas to full, read-only and project-management connections. Permission ceilings MUST be enforced when a tool is invoked, not by hiding tools from the client.

#### Scenario: Read-only connection

- **WHEN** a client connects with the read-only permission profile
- **THEN** it receives the same canonical tool catalog as a full connection
- **AND** state-changing operations, source-file reads and publication handoff are denied at invocation
- **AND** read-only status, task, specification and diagnostics operations remain available
- **AND** bounded workspace Git status remains available

#### Scenario: Project-management connection

- **WHEN** a client connects with the project-management profile
- **THEN** it receives the same canonical tool catalog
- **AND** catalog-scoped project attachment is allowed
- **AND** bounded workspace Git status remains available
- **AND** source-file reads and every other state-changing operation are denied

#### Scenario: Workspace registration boundary

- **WHEN** ChatGPT needs to attach a project
- **THEN** it discovers Git roots only inside the operator-configured project catalog
- **AND** attaches only the explicitly selected result
- **AND** MCP does not expose unrestricted absolute-path workspace registration

### Requirement: ChatGPT claims use operator-approved test profiles

MCP Lab MUST resolve worker images and verification argv from an operator-owned allowlist rather than accepting arbitrary model-supplied commands or images.

#### Scenario: Discover approved profiles

- **WHEN** ChatGPT requests available test profiles
- **THEN** MCP Lab returns only profiles configured by the operator
- **AND** exposes only each profile ID and whether it is the configured default
- **AND** does not disclose worker-image references, executable paths, fixed argv or other operator configuration values
- **AND** validates the full profile internally before exposing its safe metadata
- **AND** the execution Broker independently enforces its worker-image allowlist at launch

#### Scenario: Claim a task

- **WHEN** ChatGPT claims a Beads task using a profile ID
- **THEN** MCP Lab resolves the worker image and check argv from the operator configuration
- **AND** rejects an unknown profile
- **AND** the Broker rejects any image absent from its own allowlist
- **AND** does not accept model-supplied worker images, check commands, executors or local patch paths

### Requirement: Broker staging paths remain host-visible and private

MCP Lab MUST keep Broker-owned worker staging under the configured execution
root, rather than a container-private temporary directory, so the Docker
daemon can resolve bind-mount sources when the same host path is mounted into
a future Broker sidecar.

#### Scenario: Default Broker staging home

- **WHEN** the Broker starts without an explicit staging-home override
- **THEN** it creates `<execution_root>/broker-home` as an owner-only directory (0700)
- **AND** refuses a symlink, non-directory, wrong-owner or overly permissive pre-existing path
- **AND** stages frozen worker checkouts beneath that directory
- **AND** startup reconciliation removes stale staging left by an interrupted process

### Requirement: ChatGPT can create and maintain native Beads tasks

MCP Lab MUST expose bounded native Beads operations that allow ChatGPT to search, create, update and link tasks without creating a parallel task registry.

#### Scenario: Provision a store for a read-only workspace

- **WHEN** ChatGPT creates the first native task for a registered workspace without a project-local `.beads` directory
- **THEN** MCP Lab provisions one private external Beads store under its owner-only state directory, isolated by workspace ID
- **AND** initializes it with the pinned Beads binary using `BEADS_DIR` and `--stealth`
- **AND** leaves the selected source checkout, its Git metadata and its agent files unchanged

#### Scenario: Read tasks without implicit initialization

- **WHEN** ChatGPT lists tasks for a workspace that has no initialized Beads store
- **THEN** MCP Lab reports that the store is not initialized
- **AND** does not create or modify any persistent state

#### Scenario: Concurrent first writes share one store

- **WHEN** multiple clients create or update the first Beads task for the same registered workspace concurrently
- **THEN** MCP Lab serializes external-store provisioning with an owner-only per-workspace process lock
- **AND** exactly one native Beads initialization runs
- **AND** first-time initialization holds the shared maintenance barrier used by backups, so a backup cannot capture a partial store
- **AND** a private readiness receipt is written only after native initialization and store validation succeed
- **AND** later writes use the readiness receipt as a lock-free provisioning fast path
- **AND** every caller reuses the same validated store
- **AND** unrelated workspaces can provision their stores independently

#### Scenario: Backup cannot capture an initializing Beads store

- **WHEN** a managed Beads store is provisioned or mutated while backup/restore requests the exclusive state maintenance barrier
- **THEN** first-time provisioning, native reads and native writes hold the shared maintenance barrier
- **AND** normal readers and writers acquire the per-workspace lock in shared mode for the complete CLI operation
- **AND** initialization holds the per-workspace lock exclusively and publishes the readiness receipt only after completion
- **AND** backup/restore cannot capture a partially initialized store or overlap a native read or mutation
- **AND** read-only task lookup opens the workspace lock without creating it, then waits for an existing initialization lock

#### Scenario: Reuse an existing task

- **WHEN** ChatGPT searches for work matching a request
- **THEN** MCP Lab returns a bounded projection of matching native Beads tasks
- **AND** ChatGPT can continue an existing task instead of creating a duplicate

#### Scenario: Create a task idempotently

- **WHEN** ChatGPT creates a task with a stable idempotency key
- **THEN** MCP Lab creates the native Beads issue with a deterministic ID
- **AND** a retry with the same key returns the same issue only when its identity and content match
- **AND** a conflicting reuse of the key is rejected

#### Scenario: Update task state safely

- **WHEN** ChatGPT updates a task with the expected current status and assignee
- **THEN** MCP Lab uses native conditional update semantics
- **AND** a concurrent ownership/status change returns a conflict
- **AND** task closure remains guarded by a verified run receipt

#### Scenario: Link task dependencies

- **WHEN** ChatGPT adds or removes a dependency between two native tasks
- **THEN** MCP Lab validates both IDs and delegates cycle detection to Beads
- **AND** retries do not create duplicate edges

### Requirement: Beads completion records an exact source receipt

MCP Lab MUST record the run identity, source base commit and approved verified tree in the native Beads completion receipt.

#### Scenario: Complete a verified task

- **WHEN** ChatGPT completes a task after a successful check and approved independent review
- **THEN** the native Beads task is closed with a receipt containing the MCP Lab run ID, base commit and verified tree
- **AND** a retry returns the same receipt without duplicating or changing the native close
- **AND** a task closed with a different receipt is not silently adopted
- **AND** when a local publication exists, its attempt-bound branch and commit are included in the Beads completion receipt

#### Scenario: Check local publication evidence before a fresh close

- **WHEN** a completion would use an existing local publication receipt for the first native close
- **THEN** the recorded commit must still have the exact verified tree and sole approved base parent
- **AND** the commit must be present at the recorded ref or already be part of the checkout's history
- **AND** past completion receipts remain retryable without recreating a removed branch
- **AND** a review-only task can be completed without publishing a branch

### Requirement: ChatGPT can author OpenSpec changes

MCP Lab MUST expose bounded OpenSpec authoring over registered workspaces using the pinned upstream CLI and safe content writes.

#### Scenario: Create a significant change

- **WHEN** ChatGPT creates an OpenSpec change for substantial engineering work
- **THEN** MCP Lab creates it through the pinned native OpenSpec CLI
- **AND** returns the change ID and next-artifact instructions

#### Scenario: Read and update an artifact

- **WHEN** ChatGPT reads or updates an allowlisted OpenSpec artifact
- **THEN** MCP Lab limits access to the selected registered workspace and approved artifact paths
- **AND** updates require the expected SHA-256 to match the current file
- **AND** writes are atomic and reject symlink/hardlink escapes, FIFOs, NUL bytes and unsupported control characters

#### Scenario: Validate a change

- **WHEN** ChatGPT validates a change
- **THEN** MCP Lab runs pinned strict native validation without mutating the workspace

### Requirement: ChatGPT can load pinned Superpowers skills

MCP Lab MUST make the selected pinned upstream Superpowers instructions available to ChatGPT as read-only content.

#### Scenario: Discover skills

- **WHEN** ChatGPT requests the skill catalog
- **THEN** MCP Lab lists only skills pinned in the validated component manifest
- **AND** reports the exact upstream version, commit and content digest

#### Scenario: Read a skill

- **WHEN** ChatGPT requests one allowlisted skill by ID
- **THEN** MCP Lab verifies its Git blob SHA against the pinned manifest before returning UTF-8 content
- **AND** does not execute or interpret the skill as a command

### Requirement: ChatGPT can refresh Codebase Memory safely

MCP Lab MUST expose exact-revision status and indexing for registered workspaces while preserving Codebase Memory as a derived index.

#### Scenario: Inspect index freshness

- **WHEN** ChatGPT checks a workspace and requested coverage
- **THEN** MCP Lab returns fresh/stale/missing status and structured reasons from the existing receipt verifier

#### Scenario: Index a clean revision

- **WHEN** ChatGPT requests indexing with an expected Git HEAD
- **THEN** MCP Lab indexes only a clean registered workspace at that exact revision
- **AND** publishes a receipt only if Git remains unchanged throughout indexing

#### Scenario: Refuse dirty or stale source

- **WHEN** the workspace is dirty or HEAD differs from the expected revision
- **THEN** MCP Lab refuses indexing and publishes no receipt

### Requirement: ChatGPT can inspect and patch a registered workspace

MCP Lab MUST expose bounded Git status and file reads for one registered workspace and accept patch content without requiring a Core-local filesystem path.

#### Scenario: Inspect repository state

- **WHEN** ChatGPT requests Git status for a registered workspace
- **THEN** MCP Lab returns HEAD, branch, staged, unstaged and untracked path metadata
- **AND** does not return file contents or ignored paths

#### Scenario: Read a source file

- **WHEN** ChatGPT reads a file from HEAD or explicitly requests worktree mode
- **THEN** MCP Lab confines the read to the selected workspace
- **AND** rejects traversal, symlinks, hardlinks, FIFOs, binaries, secrets, ignored files and oversized content
- **AND** returns the exact HEAD and content SHA-256

#### Scenario: Submit a candidate patch

- **WHEN** ChatGPT submits a UTF-8 unified diff with the current run and attempt token
- **THEN** MCP Lab stages the content in private run state and applies it only to the disposable checkout
- **AND** the original user worktree, tracked modifications and untracked files remain unchanged

### Requirement: ChatGPT can review and hand off a verified candidate

MCP Lab MUST expose independent review, a read-only publication preview, a bounded GitHub export and a local-only branch publication path for the exact approved candidate. GitHub network writes MUST be performed by ChatGPT's connected GitHub integration, not by the network-isolated MCP Core. Local Git writes MUST be delegated to the Host Execution Broker. Every publication receipt MUST be recorded only after explicit user confirmation.

#### Scenario: Independent review

- **WHEN** ChatGPT requests review for the current attempt
- **THEN** MCP Lab uses the operator-configured reviewer executable
- **AND** the reviewer is bound to the exact verified tree and current attempt token

#### Scenario: Publication preview

- **WHEN** ChatGPT requests a preview
- **THEN** MCP Lab returns changed paths, diff statistics, base commit, verified tree and project binding
- **AND** performs no remote write

#### Scenario: Confirmed candidate export

- **WHEN** the user explicitly confirms publication and ChatGPT requests an export for the current attempt
- **THEN** MCP Lab exports only bounded UTF-8 regular-file operations for the approved verified tree
- **AND** returns the bound repository, exact base commit, verified tree and deterministic branch hint
- **AND** rejects stale attempts, unapproved reviews, binary/oversized files and unregistered repositories

#### Scenario: Connected GitHub Draft PR

- **WHEN** ChatGPT uses its connected GitHub integration after explicit confirmation
- **THEN** it requires the bound default branch head to equal the exported base commit
- **AND** creates the tree from exported file operations and requires the GitHub tree SHA to equal the verified tree
- **AND** creates a deterministic branch and Draft PR without granting network access to MCP Core

#### Scenario: Publication receipt

- **WHEN** ChatGPT records the created Draft PR
- **THEN** MCP Lab verifies the current Beads attempt, project binding, base commit and verified tree
- **AND** records the GitHub repository, branch, commit and Draft PR URL
- **AND** rejects a stale attempt or a conflicting publication receipt

### Requirement: Confirmed local Git publication

MCP Lab MUST expose a local publication operation for a registered workspace with no GitHub destination. It MUST require the current attempt token and explicit user confirmation, and create a deterministic branch and commit whose sole parent is the recorded base and whose tree equals the independently verified tree, using a fixed broker operation, a temporary Git index and create-only ref update; it MUST NOT run arbitrary shell commands or modify the user's worktree or index.

#### Scenario: Confirmed local branch creation

- **WHEN** the user explicitly confirms the publication preview and ChatGPT calls `dev_publish_local` for the current attempt
- **THEN** the Broker requires the registered project root and resolved Git common directory, including linked-worktree metadata, to remain inside the configured project catalog
- **AND** creates `mcp-lab/run-<run-id>-attempt-<attempt-id>` in the registered repository
- **AND** the commit parent equals the recorded base commit and its tree equals the verified tree
- **AND** MCP Lab stores the branch, commit, base, tree and attempt in a local publication receipt
- **AND** the current branch, worktree files and real Git index remain unchanged

#### Scenario: Preserve unrelated local data and refuse path collisions

- **GIVEN** the source worktree contains dirty tracked files, untracked files or ignored files
- **WHEN** none of those paths overlap the candidate changes
- **THEN** local publication preserves them unchanged
- **WHEN** a candidate path overlaps one of those paths
- **THEN** the broker refuses publication without creating or moving a branch

#### Scenario: Reject stale base or conflicting local branch

- **WHEN** the source HEAD no longer equals the recorded base, or the deterministic branch exists with a different parent or tree
- **THEN** the broker refuses publication and does not move the existing ref

#### Scenario: Fail closed without broker metadata permissions

- **GIVEN** the broker workspace root is not configured or the broker cannot write Git objects, refs and reflogs
- **WHEN** ChatGPT requests local publication
- **THEN** MCP Lab returns an actionable configuration/ACL error
- **AND** performs no worktree or index write
