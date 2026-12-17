# Tasks: Native Beads ownership

## 1. Ownership delegation

- [x] 1.1 Add the native ownership primitives to `mcp_lab.beads` over the existing bounded reader: atomic claim for one principal (`update --claim`), expired-lease reclaim (`reclaim --older-than 0s`), owner-only heartbeat, and an ownership read (`show`). A failed claim distinguishes a live foreign owner from an expired lease and a missing/not-ready task. Unit tests with the fake Beads reader.
- [x] 1.2 Delegate `mcp_lab.developer.claim_task` to the native primitives with a process-bound principal and a server-generated attempt token; remove the first-party claim dictionary, its thirty-minute lease, reclaim and claim history; the run keeps `beads_principal`, `beads_attempt` and the advisory label.
- [x] 1.3 Wire the ownership identity into the `dev_*` tools: the principal is the server process identity (the MCP SDK exposes no transport session id on stdio, and the stdio server process is the authorized client channel); `dev_claim` returns `attempt_id`; `dev_submit`, `dev_results` and `dev_resume` accept the optional `attempt_id` and fence superseded tokens; `agent_id` becomes an advisory label; `MCP_INTERFACE_VERSION` bumped to 2.
- [x] 1.4 Refresh the native lease where work happens: agent activity heartbeats the task when the run principal matches the server principal and reports a transferred ownership instead of continuing; the coordinator heartbeats when an attempt starts; completion verifies ownership before closing the task.
- [x] 1.5 Reconcile the claim-to-run window without a new service: proven by test that a crash between the Beads claim and the run record recovers through native lease expiry plus the idempotent submission, and that a mid-flight ownership transfer yields exactly one recorded result.

## 2. Qualification and closure

- [x] 2.1 Update and extend the test suite: claim/reclaim/heartbeat unit tests, stale-attempt fencing including same-agent reclaim (ABA), an 8-thread convergence test against the native claim path, and contract tests for the new tool fields.
- [x] 2.2 Full unit/integration suite locally and on the deployment host, strict OpenSpec validation, ROADMAP update, and archive after equivalence evidence; remaining external blockers recorded in the ROADMAP.