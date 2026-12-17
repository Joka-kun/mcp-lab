# Design: Native Beads ownership

## D1 — One ownership authority: the Beads task store

The native primitives qualified on the deployment host are the ownership mechanism:

- `bd --actor <principal> update <task> --claim` is atomic; at 32 concurrent
  actors exactly one process obtained ownership, and a non-owner claim or
  heartbeat on a live task failed.
- `bd --actor <principal> heartbeat <task>` refreshes the owner's five-minute
  lease; a non-owner heartbeat failed.
- `bd reclaim --id <task> --older-than 0s` releases an expired lease (count
  1) and never an active one (count 0).
- Conditional updates reject stale writes with exit 13 after a handoff.

The first-party claim ledger is removed: the run keeps `beads_principal`,
`beads_attempt` and the advisory `beads_label` instead of the claim
dictionary, its thirty-minute lease and its claim history. The SQLite request
key (`beads:<task>`) still guarantees one run per task and idempotent
submissions; it is a submission key, not an ownership authority.

Ownership reads use the existing bounded Beads reader; no new process model,
no Dolt access outside `bd`.

## D2 — Identity bound to the authorized process and the attempt

The MCP SDK exposes no transport session id on stdio (`Context.session_id`
is null there), and in the stdio deployment the server process *is* the
authorized client channel: the tunnel runs one MCP server child process per
connection. The ownership principal is therefore a per-process identity
(`mcplab-<random>` generated at server start) that the client never chooses;
the client-supplied `agent_id` is stored only as an advisory label. A server
restart or reconnect changes the principal, so ownership survives only
within the lease window — after five idle minutes another session may
reclaim, which is the honest behaviour of the qualified mechanism. When a
future transport provides a session id, it refines the process identity
without changing this contract.

Each successful claim generates a server-side attempt token
(`uuid4().hex`) stored on the run and returned to the client. `dev_submit`,
`dev_results`, `dev_resume` and `dev_complete` accept the token; a submission
carrying a superseded token is rejected. This fences stale workers **including
the same process reclaiming the same task**: every claim mints a new token,
so results from an earlier ownership period cannot merge.

## D3 — Activity refreshes the native lease

Agent activity (`dev_context`, `dev_submit`, `dev_results`, `dev_resume`)
heartbeats the task when the run's principal matches the server principal.
A heartbeat rejected by Beads means ownership was transferred; the tool
reports it instead of silently continuing. The coordinator heartbeats the
task when an attempt starts, so a running attempt keeps its lease; the
default per-attempt timeout (180 s) stays below the five-minute lease, and a
longer custom timeout renews on the next activity.

## D4 — Reconciliation of the claim-to-run window without a new service

`dev_claim` claims in Beads first, then creates the SQLite run through the
existing idempotent `start_run`. A crash inside that window leaves a Beads
ownership with no run; no new reconciler is needed:

- the ownership expires with the native lease (five minutes);
- the next claim reclaims it (`reclaim` count 1) and the idempotent
  submission creates the missing run — the same principal or another;
- a run whose ownership was transferred mid-flight is fenced by the attempt
  token and by the completion ownership check, so exactly one result is ever
  recorded and the Beads task is closed with a single CAS-verified receipt.

Invariant: Beads owns task and owner; SQLite owns execution state, attempts,
results and audit; the attempt token binds one ownership period to one run
attempt.

## D5 — Tool contract

`dev_claim` gains an `attempt_id` result field; `dev_submit`, `dev_results`
and `dev_resume` gain an optional `attempt_id` argument; `agent_id` becomes
an optional advisory label. The MCP interface version bumps to 2 because a
coordinating client must carry the attempt token to fence stale results.
The read-only tool set keeps the same membership; no security boundary moves.

## Alternatives considered

- **Keep the SQLite ledger and mirror Beads ownership:** rejected — two
  authorities for one responsibility; the mirror can drift and the ledger is
  invisible to external Beads clients.
- **A dedicated reconciler service or scan:** rejected — native lease expiry
  plus idempotent re-claim closes the window without new moving parts.
- **Trusting the client-supplied `agent_id`:** rejected — any client can name
  itself; the process identity is server-generated.
- **Per-connection principals with an operator-issued roster:** deferred —
  needs an authentication channel the stdio deployment does not have yet.

## Risks / trade-offs

- A server restart mid-work changes the principal; the task is recoverable
  only after the native lease expires. This is bounded (five minutes) and
  visible, unlike the removed thirty-minute private ledger.
- Sessions multiplexing through one tunnel share one server process and one
  principal; the attempt token distinguishes ownership periods even within
  one process.
- `bd` subprocess calls add bounded latency to claim/heartbeat paths; they
  reuse the existing 30-second bounded reader and never shell out.