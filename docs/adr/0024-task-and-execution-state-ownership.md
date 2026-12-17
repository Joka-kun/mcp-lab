# ADR 0024: Keep task ownership separate from execution state

- **Status:** Accepted
- **Date:** 2026-12-06
- **Supersedes:** [ADR 0009 task-ownership decision](0009-native-developer-ecosystem.md)

## Context

Earlier planning assigned MCP Lab engineering issues to GitHub Issues and treated Beads as a qualification-only candidate. The repository has since adopted a Beads seed registry for engineering work. Keeping the old decision in current architecture documentation would imply an unnecessary remote dependency and create two task authorities.

## Decision

- Beads is the task and dependency authority for MCP Lab engineering in the designated checkout. The repository tracks only its seed backlog; live Beads data remains checkout-local.
- Beads is the native engineering task provider. The existing read-only operator-side GitHub issue inspection and external GitHub collaboration may be used for feedback and selective triage into Beads. Do not introduce a second task authority, issue synchronization or mandatory remote access. Reconsider additional providers only against demonstrated requirements and independent qualification.
- OpenSpec owns specifications and change lifecycle.
- MCP Lab SQLite owns execution attempts, leases, recovery and delivery intent. It does not duplicate task records.
- GitHub owns remote repositories, branches, pull requests, CI and releases. MCP Lab does not require GitHub Issues to run locally.
- Beads artifact qualification uses disposable fixtures and never changes the designated live task store.

## Consequences

- Local engineering task management works without GitHub Issues access.
- Task IDs and dependencies have one authority per project; execution history stays in the separate SQLite journal.
- The old GitHub Issues task-authority decision is retained in history but no longer governs the product.
