# Proposal: Beads ownership hardening

## Why

An independent source review of the native Beads ownership implementation
(PR #177) found twelve critical defects between the shipped code and the
mission requirements. The native ownership primitives are qualified, but the
application layer around them let an agent bypass authority, leaked the
ownership token through reads, closed tasks with an unguarded write, and had
no proof through the real stack:

1. The attempt token was optional: a missing token became an implicit bypass
   of every ownership check instead of an explicit failure.
2. State-changing developer tools (`dev_claim`, `dev_submit`, `dev_resume`,
   `dev_complete`) were exposed in read-only mode, breaking the read/authority
   boundary.
3. The pure reads (`dev_context`, `dev_results`) refreshed the ownership lease
   as a side effect and could disclose the attempt token.
4. There was no explicit, authorized lease-renewal operation for long agent
   work.
5. Completion closed the task with an unconditional `close --reason`, so a
   handoff between the verification check and the close could overwrite the
   new owner's task.
6. A losing claimant could still create or mutate the execution record and
   could observe the owner's attempt token.
7. A claim without a patch or executor failed outright, although an external
   agent workflow needs exactly that shape.
8. A transferred ownership during verification was reported as "missing or
   not ready", hiding the real cause.
9. An unqueued Beads run crashed with `KeyError: 'request_key'` because the
   request key was recorded only on the queued path.
10. Dispatch read the run record twice per candidate (memory and CPU budgets
    separately).
11. A growing-capacity dispatch test was flaky on committed code.
12. No test drove the real stack: every ownership test ran against a fake
    Beads store, so the MCP tool surface, the native `bd` binary and the
    SQLite run store were never proven together.

## What changes

- The current attempt token is mandatory for every agent state change
  (submit, heartbeat, resume, complete) and is verified under the same lock
  as the mutation it authorises; a missing or superseded token is an explicit
  failure, never an implicit bypass. The operator CLI remains the separately
  authorized path.
- The state-changing developer tools move behind the read-only flag; the MCP
  interface version rises to 3. `dev_context` and `dev_results` become pure
  reads that never renew the lease and never disclose the token; a new
  `dev_heartbeat` is the explicit, authorized lease renewal.
- Completion closes the task with a native CAS update guarded by
  `--if-assignee`/`--if-status`, so a handoff between check and write can
  never be overwritten; a failed precondition is reported as a transferred
  ownership.
- A losing claimant neither creates nor mutates the execution record: it
  receives the recorded run (when one exists) and the current owner, and the
  owner's token is not disclosed.
- A claim without a patch or executor creates an `awaiting_candidate` run for
  the external-agent workflow; the request key is recorded on both paths.
- A transferred ownership is reported explicitly ("the task ownership was
  transferred to …") instead of surfacing as a generic readiness failure.
- Dispatch resolves both budgets from a single store read per candidate.
- A real integration test drives MCP + native Beads + SQLite end to end
  (dev_tasks → dev_claim → dev_submit → dev_heartbeat → dev_complete),
  skipped unless `MCP_LAB_TEST_BEADS_BIN` points to the pinned `bd`
  executable, and executed on the deployment host verification host.

## Impact

- Affected specs: `developer-control-plane` (MODIFIED
  "Independent agent coordination" and "Beads and SQLite ownership
  reconciliation", ADDED "Read and authority boundary").
- Affected code: `mcp_lab.developer`, `mcp_lab.server`, `mcp_lab.beads`,
  `mcp_lab.orchestrator`, `mcp_lab.status`, tests and the CI inventory smoke.
- No migration: the run schema is unchanged and the interface version bump is
  reported through `lab_status`.