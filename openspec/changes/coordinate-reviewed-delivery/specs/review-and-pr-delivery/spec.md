# Delta: Coordinate reviewed delivery

## ADDED Requirements

### Requirement: Inventory verified delivery candidates

The coordinator SHALL expose a workspace-scoped, cursor-paged inventory of verified runs through `dev_queue`, bound to each run's base revision, exact tree, and review verdict.

#### Scenario: Continue inventory

- **WHEN** an authorized caller requests a workspace inventory with a valid cursor
- **THEN** the coordinator returns the next page and a continuation cursor, limited to that workspace
- **AND** matching base/tree candidates are deduplicated
- **AND** stale bases and conflicting tree or review evidence are signaled rather than silently treated as eligible
- **AND** no access tokens or other credentials are returned

#### Scenario: Cursor or workspace is invalid

- **WHEN** a cursor is invalid, stale, or used outside its workspace
- **THEN** the coordinator refuses continuation and requires a fresh inventory; it does not disclose another workspace's runs

### Requirement: Preview approved candidates

The coordinator SHALL provide a paged preview containing only candidates whose verified tree has an approval bound to the same base and tree.

#### Scenario: Preview an approved candidate

- **WHEN** the caller requests a preview page
- **THEN** each listed candidate includes its run, base, tree, and review evidence
- **AND** unapproved, stale, or conflicting candidates are excluded and their status is signaled

### Requirement: Integrate and reverify exact trees

The coordinator SHALL integrate candidates in an isolated workspace and reverify the exact resulting tree before delivery eligibility.

#### Scenario: Integration changes the tree

- **WHEN** integration produces a tree different from the approved candidate tree
- **THEN** the prior verification and review do not authorize delivery of that result
- **AND** the resulting tree requires fresh verification and review

#### Scenario: Integration fails

- **WHEN** isolated integration or reverification fails
- **THEN** no candidate is marked delivery-eligible and the failure is reported without modifying the live workspace

### Requirement: Serialize coordination and reject blocked work

The coordinator SHALL protect a live claim within the same process and SHALL NOT claim a task whose queue state or dependencies are blocked.

#### Scenario: Concurrent same-process requests

- **WHEN** concurrent requests attempt to claim the same live work
- **THEN** at most one claim succeeds and the other receives a conflict signal

#### Scenario: Task is blocked

- **WHEN** a candidate's task is blocked
- **THEN** coordination refuses the claim and reports the blocked condition without bypassing the guard

### Requirement: Gate main and production delivery

The coordinator SHALL require recorded evidence and explicit confirmation for gated main-branch and production progression, and SHALL retain a rollback path.

#### Scenario: Gate evidence is missing

- **WHEN** required verification/evidence or explicit confirmation is absent
- **THEN** main or production progression is refused and no deployment occurs

#### Scenario: Confirmed production rollout fails

- **WHEN** a separately confirmed rollout fails
- **THEN** the operator is given the recorded rollback procedure and evidence; rollback remains an explicit controlled action
