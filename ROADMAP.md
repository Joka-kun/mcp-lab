# MCP Lab roadmap

This roadmap records project milestones. OpenSpec owns specifications. Beads owns engineering tasks in the designated writable checkout. Its configuration and initial backlog are versioned here. The archive tag `archive/pre-main-only-20261205` retains the earlier branch tips and PR mapping.

## Shipped on main

- One stdio MCP Core and operator CLI, distributed as a wheel and standalone Docker Compose image with locked Python dependencies.
- Persistent owner-only SQLite workspace registry and explicit workspace registration.
- Checksum-pinned component installation, bounded archive extraction and concurrent installation locking.
- Bounded OpenSpec list, show, strict validation and confirmed archive through a registered workspace.
- Codebase Memory indexing with exact-revision receipts and read-only, freshness-gated Scout search and trace.
- A shared native process runner and workspace resolver. Performance measurements live in [the benchmark notes](docs/performance.md).

The 2026-12-05 mini-PC release verified 165 tests, the wheel, Compose isolation and persistent registry, Gitleaks, and real OpenSpec and Codebase Memory workflows, including a long checkout path. The exact revision and independent status checks are recorded in [GitHub](https://github.com/Joka-kun/mcp-lab/commit/673454e269d06ca5862ffcaf019fb7782d2214229b1f791fcee5409829732bfd). Automatic GitHub-hosted CI remains blocked by the account payment or spending-limit check.

The Docker image carries pinned Beads, OpenSpec and Codebase Memory executables in a cached build layer. Project data and component files have separate lifecycles.

## Development workflow

The [local-first workflow](docs/architecture.md#12-development-workflow) runs on the coordinator. The CLI verifies a patch against a recorded Git base, binds separate reviewer approval to the tested tree, and offers confirmed draft PR delivery. Automatic planning and built-in model adapters remain pending.

- Local, GitHub and Hybrid attachments support arbitrary Git projects. GitHub inspection can request smaller result sets directly from the API.
- The CLI inspects checks against the recorded PR revision and supports passing Beads and OpenSpec references through the execution record and draft PR.
- Durable GitHub reconciliation, project-local Compose data and additional worker qualification remain open.

## Standalone acceptance

- Qualify remote SSH stdio and the pinned OpenAI tunnel client with a separate connector fixture.
- Implement the infrastructure profile, starting with read-only host diagnostics and scoped file and Docker inventory. Privileged operations require named helpers, confirmation and an audit record.
- Complete clean-host backup, restore and rollback exercises, signed artifact verification and native ARM64 qualification.
- Qualify component activation and updates, configurable profiles and Codebase Memory reindex/recovery.
- Verify Superpowers discovery in a supported agent harness and exercise the developer workflow end to end.
- Compare used Home Lab operations with the standalone implementation before switching production clients.

ORCH-001 adds a SQLite execution journal, recovery of interrupted Docker runs and an offline worker option. Concurrent access on one coordinator uses the per-run process lock and attempt IDs. Multi-host leases and durable GitHub effects remain follow-ups.

The queue admits one worker process per state directory. SQLite exposes queued Docker runs after saving their inputs, request keys deduplicate submission before Git inspection on a repeat, repeated completion is idempotent, and `workflow worker --once` returns the status of the scan.


The workflow database indexes workspace request keys and pending Docker runs. Existing SQLite databases upgrade automatically. See [the query benchmark](docs/performance.md#workflow-queue-indexes).

Recovery clears abandoned attempt checkouts while retaining logs and patches. Successful Docker commands rely on automatic container removal. Workers read staged Git objects from the read-only mount and keep new objects in their disposable checkout.

## Remaining orchestrator work

| Work | Acceptance |
| --- | --- |
| Product workflow and architecture | Document the end-to-end entry points, state transitions and choices that need operator input |
| Operator CLI and guide | Qualify the full operator lifecycle, including inspection, cancellation of waiting runs and requeueing failed Docker runs |
| Executor adapters | Define the adapter contract and qualify one real implementation with deterministic fixtures |
| Recovery and scheduling | Persist leases, bound retries, verify interrupted execution and measure one-host concurrency |
| Worker isolation and storage | Qualify worker limits and privilege boundaries. Persist Compose data under the project directory and verify recovery |
| GitHub delivery | Persist approved remote operations, reconcile after connection loss and retain checks bound to the published SHA |
| Release acceptance | Repeat the end-to-end scenario on disposable local and Hybrid projects before switching any existing instance |

Qualify the repository-managed backup and restore workflow for the designated Beads checkout. The operator CLI reads an existing Beads task and its linked SQLite run. The CLI can enqueue a selected ready task using its Beads title and description. The operator can also pick the highest-priority ready task without a run. New Beads-admitted runs recheck readiness before claiming an attempt. An operator-configured worker can pull one ready Beads task when SQLite has no runnable work. Task lifecycle updates still need qualification. Build an operator view on the verified task and run interfaces.
