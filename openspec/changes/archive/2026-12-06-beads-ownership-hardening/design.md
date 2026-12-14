# Design: Beads ownership hardening

## Context

The native Beads ownership primitives are qualified (PR #177: atomic claim,
owner-only heartbeat, scoped reclaim, CAS updates, real lease expiry). The
independent source review found that the application layer around them did
not yet enforce the mission's authority rules. This change closes those gaps
without altering the qualified primitives or the run schema.

## Decisions

### D1 — The attempt token is mandatory, never an implicit bypass

Every agent state change (`submit`, `heartbeat`, `resume`, `complete`)
requires the current attempt token, and the token is verified under the same
run lock as the mutation it authorises (`require_beads_attempt`). A missing
token is an explicit failure ("the current attempt token is required"), a
superseded token re-fences ("the attempt is no longer current"). The CLI
keeps `require_beads_attempt=None` and remains the separately authorized
operator path; absence of a token is not a backdoor.

### D2 — The read/authority boundary follows the tool, not the client

The MCP deployment has one authenticated channel per process, so the boundary
is enforced by the server profile: state-changing developer tools are
registered only in full mode; read-only mode exposes the pure reads
(`dev_tasks`, `dev_context`, `dev_results`, `dev_queue`). Pure reads never
call the Beads heartbeat and never disclose the attempt token. Lease renewal
is an explicit, authorized operation (`dev_heartbeat`), so a monitoring read
cannot silently extend ownership. `MCP_INTERFACE_VERSION` rises to 3.

### D3 — Completion is a CAS close, not an unconditional write

`beads.complete_run` closes an owned task with
`bd update --actor <principal> --if-assignee <principal> --if-status
in_progress --status closed --notes <receipt>`. The qualified Beads contract
exits 13 and writes nothing when a precondition no longer holds, so a
handoff between the verification check and the close cannot overwrite the
new owner's task; the failure is reported as "the task ownership was
transferred before completion". Unowned runs keep the legacy
`close --reason` fallback. Idempotency accepts either `close_reason` or
`notes` as the recorded receipt.

### D4 — Losers observe, they never mutate

A losing claim resolves through the native claim status
(`claimed_by_agent`) and receives the recorded run (when one exists, via the
idempotent `beads:<task>` request key) plus the current owner. It never
calls `start_run`, so exactly one run exists per task regardless of the
number of claimants, and the owner's attempt token is not disclosed.

### D5 — External-agent claims are a first-class shape

A claim without a patch or executor queues nothing: the run is created in
`awaiting_candidate` and waits for the agent's submission. The request key
is recorded on both the queued and unqueued paths (fixing the
`KeyError: 'request_key'` crash), and `recoverable_ids` ignores
`awaiting_candidate`, so the coordinator never dispatches it.

### D6 — Transferred ownership is reported, not masked

When the live native owner of a run's task differs from the run's recorded
principal, the readiness proof raises an ownership error
("the task ownership was transferred to <principal>") instead of treating
the task as merely not ready. The deferred coordinator path keeps
re-queueing behaviour.

### D7 — One store read per dispatch candidate

`_budgets_for(run_id)` resolves the declared memory and CPU budgets from a
single run-store load, removing the duplicated admission I/O that made
dispatch timing jitter-sensitive.

### D8 — The real stack is proven, not only the fake

The new integration test drives the in-process MCP server, the pinned `bd`
binary (real claim, heartbeat, CAS close verified through `bd show`) and the
real SQLite run store. It skips unless `MCP_LAB_TEST_BEADS_BIN` is set, so
the default suite stays binary-free and the test executes on the deployment host
verification host.