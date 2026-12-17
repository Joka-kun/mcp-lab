# project-git-lifecycle Specification

## Purpose

Give MCP Lab one bounded Project Manager surface for the whole Git project
lifecycle: inspect, compare, validate, import, move, preview and safely apply
merges of registered repositories, preserving history without ever mutating a
source worktree, index or existing ref.

## Requirements

### Requirement: Bounded Git project inspection

MCP Lab MUST expose bounded, read-only inspection of a registered Git project
through one Project Manager surface, without accepting arbitrary paths or
arbitrary command strings.

#### Scenario: Inspect a registered project source

- **WHEN** an operator requests inspection of a registered workspace
- **THEN** MCP Lab resolves and revalidates the registered canonical root
- **AND** re-verifies that the root is the Git top level
- **AND** returns HEAD, current branch, dirty summary, remotes, commit count,
  root commit, object format and repository size
- **AND** performs no write to the repository

#### Scenario: Inspect a project that is not a Git repository

- **WHEN** the registered root is not a Git repository or is not its top level
- **THEN** MCP Lab refuses with a typed error
- **AND** does not fall back to an arbitrary host path

#### Scenario: List branches, history and remotes

- **WHEN** an operator requests branches, bounded history or remotes for a
  registered workspace
- **THEN** MCP Lab returns the bounded listing
- **AND** redacts credentials from every remote URL
- **AND** never fetches, checks out or rewrites anything

### Requirement: Repository validation and rollback capability

MCP Lab MUST be able to validate a registered Git repository and report whether
its history can be rolled back.

#### Scenario: Validate a healthy repository

- **WHEN** an operator validates a registered workspace
- **THEN** MCP Lab checks the Git top level, HEAD and ref sanity and runs a
  connectivity-only integrity check
- **AND** reports the result without modifying the repository

#### Scenario: Validate a damaged repository

- **WHEN** the integrity check reports missing or corrupt objects
- **THEN** MCP Lab reports the failure
- **AND** leaves the repository untouched

### Requirement: Two-repository comparison

MCP Lab MUST compare two registered Git repositories and report their
relationship, including duplicate-clone evidence.

#### Scenario: Compare repositories with shared history

- **WHEN** an operator compares two registered workspaces
- **THEN** MCP Lab fetches both branches into one disposable scratch repository
- **AND** reports the merge base, ahead/behind counts and file differences
- **AND** leaves both source repositories unmodified

#### Scenario: Compare repositories with independent history

- **WHEN** the two repositories have no merge base
- **THEN** MCP Lab reports unrelated histories
- **AND** still reports file differences and tree identity

#### Scenario: Detect duplicate clones

- **WHEN** two registered projects share a remote URL or a root commit
- **THEN** MCP Lab reports them as duplicate clones or related projects
- **AND** identifies the shared evidence

### Requirement: Merge preview before apply

MCP Lab MUST preview a merge before applying it and MUST persist a plan that
binds the preview to the apply.

#### Scenario: Preview a merge with shared history

- **WHEN** an operator previews a merge of a source project into a target
  project
- **THEN** MCP Lab computes the result in a disposable scratch repository
- **AND** persists a plan recording both workspace ids, roots, branches,
  observed HEADs, merge base, destination, strategy, result tree, conflicts and
  changed files
- **AND** modifies neither source repository

#### Scenario: Preview a merge with independent history

- **WHEN** the two repositories have no merge base
- **THEN** MCP Lab previews the merge with unrelated histories allowed
- **AND** preserves both histories in the planned result

#### Scenario: Preview into a subdirectory

- **WHEN** the operator requests a destination subdirectory
- **THEN** the planned result places the source tree under that prefix
- **AND** preserves the source history

#### Scenario: Preview reports conflicts

- **WHEN** the planned merge conflicts
- **THEN** the plan lists the conflicted paths
- **AND** the plan records the chosen conflict strategy

#### Scenario: Apply without a preview

- **WHEN** an operator applies a merge for an unknown or expired plan
- **THEN** MCP Lab refuses before writing anything

### Requirement: Safe merge apply

MCP Lab MUST apply a previewed merge as one new uniquely named branch in the
target repository, through the Host Execution Broker, without touching either
source worktree or index.

#### Scenario: Apply a confirmed conflict-free merge

- **WHEN** an operator applies a confirmed, unexpired, conflict-free plan
- **THEN** MCP Lab re-resolves both workspaces and re-observes both HEADs
- **AND** recomputes the merge and requires the recomputed tree to equal the
  planned tree
- **AND** transfers the result objects into the target repository
- **AND** creates the result branch with one compare-and-swap ref transaction
  that verifies the target HEAD and creates the branch only if absent
- **AND** returns a receipt with the branch, commit, tree, parents and the
  confirmed unchanged worktree and index

#### Scenario: HEAD changed between preview and apply

- **WHEN** either source HEAD differs from the HEAD recorded in the plan
- **THEN** MCP Lab refuses
- **AND** creates no branch

#### Scenario: Result branch already exists

- **WHEN** the target repository already contains the result branch
- **THEN** MCP Lab refuses to overwrite it
- **AND** reports the existing branch

#### Scenario: Conflicting merge without a strategy

- **WHEN** the plan conflicts and the strategy is refuse
- **THEN** MCP Lab refuses to apply
- **AND** lists the conflicted paths

#### Scenario: Conflicting merge with an explicit strategy

- **WHEN** the plan conflicts and the strategy selects one side
- **THEN** MCP Lab resolves each conflicted path to that side's content
- **AND** records the resolution in the receipt

#### Scenario: Repeated apply of the same plan

- **WHEN** the same plan is applied again after a successful apply
- **THEN** MCP Lab returns the existing receipt without creating a second
  branch

#### Scenario: Unavailable source repository

- **WHEN** the source workspace is missing, replaced or not a Git repository
- **THEN** MCP Lab refuses with a typed error
- **AND** leaves the target repository unmodified

#### Scenario: Interrupted apply

- **WHEN** an apply is interrupted before the ref transaction commits
- **THEN** no branch exists and the plan remains non-final
- **AND** a later apply re-verifies and either completes or refuses

### Requirement: Credential and path safety

MCP Lab MUST NOT leak Git credentials and MUST NOT escape the selected
workspaces during any Git lifecycle operation.

#### Scenario: Remote URLs contain credentials

- **WHEN** a remote URL embeds a user, token or password
- **THEN** MCP Lab redacts the credential before returning the URL

#### Scenario: Path traversal or symlinked root

- **WHEN** a registered root is a symlink or has been replaced
- **THEN** MCP Lab refuses through the canonical workspace resolver
- **AND** never reads or writes outside the selected workspace
