# MCP Lab engineering contract

## Source-of-truth ownership

- **Beads** owns engineering tasks, dependencies, blockers and claims. Do not duplicate its task graph in Markdown or GitHub Issues.
- **OpenSpec** owns significant requirements, proposals, design decisions and change lifecycle.
- **Codebase Memory** owns its derived code index. Its results are trusted only after a successful index for the exact Git revision and coverage verification.
- **Superpowers** supplies the selected agent's engineering skills and methodology.
- **Git** is authoritative source history; GitHub owns PR collaboration and CI.
- **MCP Lab** owns integration, access control, lifecycle, diagnostics and acceptance evidence.

## Before implementation

1. Run bd prime, inspect bd ready, show and claim the selected task. If Beads is not initialized or available, report the blocker; do not invent task IDs or substitute a Markdown backlog.
2. When bootstrapping Beads in this repository, use bd init --skip-agents so the upstream installer does not overwrite or regenerate this project's AGENTS.md. Do not use stealth mode for the canonical project workspace.
3. For significant changes, create/update an OpenSpec change and run native validation before implementation. Keep it open until implementation and verification are complete.
4. Do not run openspec init or openspec update as a background setup step: those commands can generate or remove agent skills/commands and touch files outside the repository. Use the pinned standalone CLI for validation; make agent-harness setup a separately reviewed action.
5. Inspect the smallest relevant source surface. Use Codebase Memory only with a fresh index tied to the exact Git SHA; otherwise read source and tests directly.
6. Use the relevant Superpowers skills: brainstorming/design when choices remain, TDD for code, systematic debugging for failures, and verification-before-completion before reporting success.

## Safe implementation

- Prefer existing upstream components over new internal implementations.
- Keep one canonical executable MCP tool surface; do not create a parallel registry.
- Use fixed executables and structured argv for subprocesses. Never accept arbitrary shell command strings.
- Bound cwd, environment, timeout, output and cancellation for every child process.
- Scope file access to explicitly selected workspaces and reject traversal and symlink escapes.
- Keep secrets out of Git, logs, test fixtures and generated artifacts.
- Never add raw Docker socket, unrestricted shell, root or host-network access to the Core.
- Require named operations and explicit confirmation for privileged or destructive infrastructure actions.
- Never claim an install, index, test, deployment or update succeeded without actual evidence.

## Completion and roadmap

A task is complete only with the required tests, a source commit, revision-specific Codebase Memory evidence, OpenSpec verification/archive where applicable, and a Beads close record containing the actual commit and verification evidence.

Update root ROADMAP.md after every project work session. It is a milestone/status view, not a duplicate task tracker.

## Bootstrap caveat

Beads 1.3.4 amd64 artifact verification, scratch init/create/dependency/ready/claim/close, and Dolt backup/restore are verified in CI with telemetry disabled. The fixture uses --skip-agents and verifies that AGENTS.md is preserved. The canonical project Beads workspace, ARM64 execution and remote Dolt sync remain pending. OpenSpec 2.3.0 strict validation is verified in CI, but its archive lifecycle remains pending. Codebase Memory 0.12.1 amd64 fast-index, search/coverage and restricted scout MCP STDIO smoke tests are verified in CI. Signed checksum verification, ARM64, exact Git SHA freshness/staleness, rebuild/restore and managed lifecycle remain pending. Superpowers skill discovery is also pending. Do not fabricate their outputs or completion receipts.
