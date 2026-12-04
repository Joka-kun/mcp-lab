# MCP Lab engineering contract

This repository is developed using the MCP Lab Developer Ecosystem. These tools have distinct ownership; do not substitute one for another.

## Before implementation

1. Use **Beads** as the task source of truth: run `bd prime`, inspect `bd ready`, show the selected task and claim it before editing. Create/link dependencies for newly discovered work. Do not use Markdown TODO lists or GitHub Issues as a parallel task tracker.
2. Use **OpenSpec** for significant requirements or architectural changes. Create/update the change proposal, delta specs, design and tasks; validate before implementation. Archive only after implementation and verification.
3. Use **Codebase Memory** to investigate repository structure, relevant symbols, dependencies and tests. Before relying on its results, run a successful fresh index for the exact Git revision and verify Git SHA and coverage. `index_status` alone is not proof of index freshness.
4. Use the relevant **Superpowers** skills. Prefer brainstorming/design before unclear changes, TDD for implementation, systematic-debugging for failures, and verification-before-completion before reporting success.

## Ownership rules

- Beads: what needs to be done and whether it is blocked/complete.
- OpenSpec: what should be built and why.
- Codebase Memory: how the codebase is structured; its index is derived and may be stale.
- Superpowers: how agents perform engineering work.
- Git: authoritative source history.
- GitHub: collaboration, pull requests and CI.
- MCP Lab: integration, access control, lifecycle and acceptance evidence.

Do not implement replacements for these systems.

## Safe implementation

- Inspect the smallest relevant source surface before editing.
- Use isolated Git branches/worktrees for parallel agents.
- Never run unrestricted shell, root operations, Docker socket operations, `git reset --hard`, `git clean`, force-push or history rewrite as a convenience.
- Keep secrets out of Git, logs, test fixtures and generated artifacts.
- Use fixed executables and argv arrays for subprocesses; do not interpolate untrusted input into shell commands.
- Keep file operations inside the selected workspace and reject symlink/path traversal escapes.
- Treat infrastructure mutations as privileged: require a named operation and explicit confirmation.
- Never claim an install, index, test, deployment or component update succeeded unless the actual operation and its evidence are available.

## Completion

A task is complete only with the required tests/security checks, a source commit, fresh Codebase Memory evidence for the resulting revision, OpenSpec verification/archive where applicable, and a Beads close record containing the actual commit and verification evidence.

Update the root `ROADMAP.md` after every project work session. It records milestones, verified state, blockers and next actions; it is not a duplicate task tracker.

## Bootstrap caveat

The repository currently contains the greenfield architecture proposal, but the four upstream tools are not yet installed/qualified in this checkout. Until the Developer profile bootstrap is implemented and verified, report Beads/OpenSpec/Codebase Memory/Superpowers operations as blocked or pending. Do not fabricate Beads IDs, OpenSpec validation results, index revisions or skill-discovery results.
