# Tasks: Beads ownership hardening

## 1. Mandatory attempt token

- [x] 1.1 `_require_attempt` makes the current token mandatory for every
  agent state change and verifies it against the recorded token before the
  mutation; `submit_result`, `resume_work`, `complete_work` and the new
  `heartbeat_work` all pass `require_beads_attempt` into the locked
  mutation, closing the TOCTOU window. Missing token → "the current attempt
  token is required"; superseded → "the attempt is no longer current";
  foreign principal → "the task ownership belongs to another session".
  Acceptance: developer tests prove each refusal and the locked-path check.
- [x] 1.2 The CLI remains the separately authorized operator path
  (`require_beads_attempt=None`); absence of a token is not a bypass for
  agent tools.

## 2. Read/authority boundary

- [x] 2.1 `dev_claim`, `dev_submit`, `dev_heartbeat`, `dev_resume` and
  `dev_complete` are registered only in full mode; read-only mode exposes
  `dev_tasks`, `dev_context`, `dev_results`, `dev_queue` (13 read-only /
  24 full tools; `MCP_INTERFACE_VERSION` = 3).
  Acceptance: server surface tests in both modes and the CI inventory smoke.
- [x] 2.2 `dev_context` and `dev_results` are pure reads: they never call
  the Beads heartbeat and never disclose the attempt token; the new
  `dev_heartbeat` is the explicit authorized renewal (owner + current token
  only; a transferred ownership is reported, not silently renewed).
  Acceptance: heartbeat-work tests and the pure-read assertions.

## 3. Guarded completion

- [x] 3.1 `beads.complete_run` closes an owned task with the CAS update
  (`--actor`, `--if-assignee`, `--if-status in_progress`, `--status closed`,
  `--notes <receipt>`); exit 13 maps to
  "the task ownership was transferred before completion" and writes nothing.
  Unowned runs keep `close --reason`. Idempotent replay accepts the recorded
  receipt as `close_reason` or `notes`.
  Acceptance: FakeBeads CAS model tests (refusal on transfer, untouched
  task, one receipt, idempotent repeat) and the real-`bd` integration test.

## 4. Claim semantics

- [x] 4.1 A losing claimant neither creates nor mutates the execution
  record: it receives the recorded run (via the idempotent `beads:<task>`
  key) or `None`, plus the current owner; the owner's token is not
  disclosed. Acceptance: sequential and 8-thread convergence tests.
- [x] 4.2 A claim without a patch or executor creates an
  `awaiting_candidate` run (external-agent workflow); the request key is
  recorded on both paths (fixing `KeyError: 'request_key'`); the coordinator
  never dispatches `awaiting_candidate`. Acceptance: the awaiting-candidate
  test and the full suite.

## 5. Reporting and dispatch

- [x] 5.1 A transferred ownership during an agent-driven submit/retry is
  reported as "the task ownership was transferred to <principal>" instead of
  "missing or not ready"; the deferred coordinator path keeps re-queueing.
  Acceptance: the transferred-ownership tests.
- [x] 5.2 `_budgets_for` resolves memory and CPU budgets from a single
  store read per dispatch candidate; the budget tests are repointed and the
  previously flaky growing-capacity test is deterministic (5/5 repeated
  runs).

## 6. Real-stack proof

- [x] 6.1 An integration test drives the in-process MCP server, the pinned
  `bd` binary and the real SQLite store: dev_tasks → dev_claim → dev_submit
  (verified) → dev_heartbeat → approved review → dev_complete, with the CAS
  close confirmed through `bd show` (status closed, receipt in notes) and
  ownership released. It skips unless `MCP_LAB_TEST_BEADS_BIN` is set.
  Acceptance: the test passes on the deployment host with Beads 1.3.4 and skips in
  the binary-free default suite.

## 7. Closure

- [x] 7.1 Full suite green locally and on the deployment host (the integration test
  executing there), `openspec validate --strict` green, ROADMAP updated,
  the corrective change committed to the PR #177 branch.