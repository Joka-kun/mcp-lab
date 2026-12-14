# Proposal: Native Beads ownership

## Why

The practical qualification on the deployment host (PR #177) proved that the pinned
Beads 1.3.4 native ownership primitives — atomic claim, owner-only
heartbeat, scoped reclaim, conditional updates (CAS, exit 13 on stale
writes), a five-minute lease with real expiry — give exactly one owner at
2, 8, 16 and 32 concurrent actors, plus Dolt backup/restore and remote
roundtrips. The first-party claim ledger in `mcp_lab.developer` (a SQLite
claim dictionary with a thirty-minute lease, reclaim and history) re-implements
a subset of that mechanism inside MCP Lab's own store, so ownership of one
engineering task currently has two authorities: the Beads task store (visible
to every external agent and tool) and the SQLite run store (visible only to
MCP Lab). Two competing ownership mechanisms invite drift, and the
client-supplied `agent_id` is trusted as authority even though any client can
claim any name.

## What changes

- Engineering-task ownership is delegated to the native Beads primitives.
  `bd update --claim`, `bd heartbeat`, `bd reclaim` and conditional updates
  become the single ownership authority for Beads-sourced tasks.
- The first-party claim dictionary, its thirty-minute lease, reclaim and
  claim history are removed after equivalence is demonstrated.
- Executor identity is bound to the server-observed MCP session
  (`Context.session_id`), not to a client-supplied name; each successful
  claim carries a server-generated attempt token. The client-supplied
  `agent_id` remains an advisory label.
- The crash window between a Beads claim and the SQLite run record is
  reconciled by the existing idempotent submission path plus native lease
  expiry — no new service and no second queue.
- Beads owns engineering tasks, dependencies and owners. SQLite owns
  execution state, attempts, results and technical audit. One authority per
  responsibility; no second source of truth.

## Scope

- `src/mcp_lab/beads.py`: native ownership primitives (claim, reclaim,
  heartbeat, ownership read) over the existing bounded-process reader.
- `src/mcp_lab/developer.py`: claim delegation, session-bound principal,
  attempt tokens, activity heartbeats, stale-attempt fencing; removal of the
  duplicated claim ledger.
- `src/mcp_lab/server.py`: the `dev_*` tools receive the MCP context, pass
  the session principal, and expose the attempt token; the contract version
  bumps because coordinating clients must account for it.
- `src/mcp_lab/orchestrator.py`: the attempt start refreshes the task lease
  (heartbeat) and completion verifies ownership before closing.
- Tests: unit, contract and concurrency coverage for the new ownership
  semantics, including same-agent reclaim (ABA) and the claim-to-run crash
  window.

## Non-goals

- No new coordination service, queue or orchestrator.
- No change to the run execution engine, admission control or budgets.
- No PostgreSQL, DBOS or Gas City adoption in this change.
- No weakening of the read-only tool surface or the security boundaries.