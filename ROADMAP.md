# MCP Lab roadmap

GitHub Issues tracks development of this repository. [#148](https://github.com/Joka-kun/mcp-lab/issues/148) is its coordination index. The archive tag `archive/pre-main-only-20261205` retains the earlier branch tips and PR mapping.

## Shipped on main

- One stdio MCP Core and operator CLI, distributed as a wheel and standalone Docker Compose image with locked Python dependencies.
- Persistent owner-only SQLite workspace registry and explicit workspace registration.
- Checksum-pinned component installation, bounded archive extraction and concurrent installation locking.
- Bounded OpenSpec list, show, strict validation and confirmed archive through a registered workspace.
- Codebase Memory indexing with exact-revision receipts and read-only, freshness-gated Scout search and trace.
- A shared native process runner and workspace resolver. Performance measurements live in [the benchmark notes](docs/performance.md).

The 2026-12-05 mini-PC release verified 165 tests, the wheel, Compose isolation and persistent registry, Gitleaks, and real OpenSpec and Codebase Memory workflows, including a long checkout path. The exact revision and independent status checks are recorded in [GitHub](https://github.com/Joka-kun/mcp-lab/commit/673454e269d06ca5862ffcaf019fb7782d2214229b1f791fcee5409829732bfd). Automatic GitHub-hosted CI remains blocked by the account payment or spending-limit check.

## Development workflow

[ORCH-001](https://github.com/Joka-kun/mcp-lab/issues/150) tracks the [local-first workflow](docs/architecture.md#12-development-workflow). The CLI verifies a patch against a recorded Git base, binds separate reviewer approval to the tested tree, and offers confirmed draft PR delivery. Automatic planning and built-in model adapters remain pending.

- [#174 Completed project connections](https://github.com/Joka-kun/mcp-lab/issues/174) adds Local, GitHub and Hybrid attachments and explicit GitHub reads.
- The [worker-isolation follow-up](https://github.com/Joka-kun/mcp-lab/issues/176) covers constrained worktree execution and project-directory Compose state. The [GitHub provider follow-up](https://github.com/Joka-kun/mcp-lab/issues/175) covers durable synchronization and remote effects. The CLI can inspect check runs on the stored PR revision.

## Standalone acceptance

- Qualify remote SSH stdio and the pinned OpenAI tunnel client with a separate connector fixture.
- Implement the infrastructure profile, starting with read-only host diagnostics and scoped file and Docker inventory. Privileged operations require named helpers, confirmation and an audit record.
- Complete clean-host backup, restore and rollback exercises, signed artifact verification and native ARM64 qualification.
- Qualify component activation and updates, configurable profiles and Codebase Memory reindex/recovery.
- Verify Superpowers discovery in a supported agent harness and exercise the developer workflow end to end.
- Compare used Home Lab operations with the standalone implementation before switching production clients.

ORCH-001 adds a SQLite execution journal, recovery of interrupted Docker runs and an offline worker option. Concurrent access on one coordinator uses the per-run process lock and attempt IDs. Multi-host leases and durable GitHub effects remain follow-ups.

The queue admits one worker process per state directory. SQLite exposes queued Docker runs after saving their inputs, request keys deduplicate submission, repeated completion is idempotent, and `workflow worker --once` returns the status of the scan.
