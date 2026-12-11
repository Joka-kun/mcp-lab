# MCP Lab engineering contract

## Sky workflow

- Route project investigation, edits, and verification through Sky first. Wait for a terminal receipt before reviewing and integrating its candidate.
- If Sky or its check environment cannot perform a required action, diagnose and repair Sky or that environment directly when necessary, without routing the repair through the broken Sky capability. Then retry the project task through Sky. Report any remaining specific blocker rather than silently bypassing it.
- When the user explicitly requests a direct action, carry it out directly; this includes updating agent instructions that Sky cannot modify.

## Source-of-truth ownership

- **ROADMAP.md** records engineering milestones and outstanding work. OpenSpec carries detailed requirements and implementation tasks. Beads owns engineering tasks in the designated writable checkout. The repository ships its configuration and initial backlog. SQLite owns execution history.
- **OpenSpec** owns significant requirements, proposals, design decisions and change lifecycle.
- **Codebase Memory** owns its derived code index. Its results are trusted only after a successful index for the exact Git revision and coverage verification.
- **Superpowers** supplies the selected agent's engineering skills and methodology.
- **Git** is authoritative source history; GitHub owns PR collaboration and CI.
- **MCP Lab** owns the self-hosted control plane: installation, workspace selection, profiles, access control, integration lifecycle, diagnostics, audit, backup and recovery.
- **Standalone product boundary:** MCP Lab must not depend on a preinstalled Home Lab or any external host-management control plane for project registration, task tracking, source access, deployment or recovery. Never query or register with an installed Home Lab AI-dev service, project registry, API or connector. Existing installations are not a source of truth.

## Before implementation

1. Check the roadmap and matching OpenSpec change for scope, dependencies and acceptance criteria. Reuse an existing implementation branch or PR when present.
2. Record the base commit and verification scope in the relevant change or PR. Use disposable workspaces to qualify native components.
3. For significant changes, create/update an OpenSpec change and run native validation before implementation. If OpenSpec is not yet installed, bootstrap its pinned standalone binary and validate; keep the change open until implementation and verification are complete.
4. Do not run `openspec init` or `openspec update` as a background setup step: those commands can generate or remove agent skills/commands and touch files outside the repository. Make agent-harness setup a separately reviewed action.
5. Inspect the smallest relevant source surface. Before using Codebase Memory graph evidence, run `mcp-lab --root <MCP-Lab-root> codebase status <workspace-id> --coverage-path <relevant-path> --require-fresh`; reindex if stale. OpenSpec and every other file/process adapter must also use a registered workspace ID, never an arbitrary path. Use source and tests directly whenever the receipt or requested coverage is missing.
6. Use Superpowers skills when they are installed in the selected agent harness. If they are unavailable, follow the corresponding engineering practice directly and never claim that a skill was invoked.

## Safe implementation

- Treat `mcp_lab.components.load_manifest` as the validated manifest boundary; do not call `validate_manifest` again on its detached result.
- Prefer existing upstream components over new internal implementations.
- Keep one canonical executable MCP tool surface; do not create a parallel registry.
- Use fixed executables and structured argv for subprocesses. Never accept arbitrary shell command strings.
- Reuse `mcp_lab._process.run_bounded_process` for native process supervision; do not create per-adapter selector, timeout or process-group implementations. The shared runner terminates pipe-holding descendants promptly when the native leader exits.
- Reuse `mcp_lab.state.resolve_workspace` for registered-root validation; do not duplicate workspace lookup/path-canonicalization logic in adapters.
- Keep fixed argv, registered-workspace validation, environment allowlists, timeout budgets, output limits and domain-specific error mapping in each adapter.
- Scope file access to explicitly selected workspaces and reject traversal and symlink escapes.
- Keep secrets out of Git, logs, test fixtures and generated artifacts.
- Never add raw Docker socket, unrestricted shell, root or host-network access to the Core.
- Require named operations and explicit confirmation for privileged or destructive infrastructure actions.
- Never claim an install, index, test, deployment or update succeeded without actual evidence.

## Completion and roadmap

A task is complete only with the required tests, a source commit, OpenSpec verification/archive where applicable, and verification evidence linked from the change or PR.

Update root ROADMAP.md after every project work session. Keep it focused on milestone status and active work.

## Qualification evidence

Use the pinned component manifest for artifact identity and the root roadmap for verification and remaining acceptance. Installing a candidate does not qualify or activate it. Keep native scratch tests separate from engineering task state.
