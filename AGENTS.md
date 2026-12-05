# MCP Lab engineering contract

## Source-of-truth ownership

- **Beads** owns engineering tasks, dependencies, blockers and claims. Do not duplicate its task graph in Markdown or GitHub Issues.
- **OpenSpec** owns significant requirements, proposals, design decisions and change lifecycle.
- **Codebase Memory** owns its derived code index. Its results are trusted only after a successful index for the exact Git revision and coverage verification.
- **Superpowers** supplies the selected agent's engineering skills and methodology.
- **Git** is authoritative source history; GitHub owns PR collaboration and CI.
- **MCP Lab** owns the self-hosted control plane: installation, workspace selection, profiles, access control, integration lifecycle, diagnostics, audit, backup and recovery.
- **Standalone product boundary:** MCP Lab must not depend on a preinstalled Home Lab or any external host-management control plane for project registration, task tracking, source access, deployment or recovery. Never query or register with an installed Home Lab AI-dev service, project registry, API or connector. Existing installations are not a source of truth.

## Before implementation

1. Check whether the project-local Beads executable and workspace are available. If they are, run `bd prime`, inspect `bd ready`, show and claim the selected task.
2. If Beads is not yet bootstrapped, do not create a circular blocker: use `mcp-lab components install beads` or `mcp-lab bootstrap --profile developer` to install only the exact pinned candidates from `versions/components.lock.json` into `.state/components/`. The installer verifies archive size and SHA-256, but installation alone does not qualify or activate a component. Then initialize the project workspace with `bd init --skip-agents`. Until that bootstrap succeeds, use the active OpenSpec change, Git branch and CI as temporary bootstrap evidence; do not invent Beads IDs or claim that Beads is active. Do not use stealth mode for the canonical project workspace.
3. For significant changes, create/update an OpenSpec change and run native validation before implementation. If OpenSpec is not yet installed, bootstrap its pinned standalone binary and validate; keep the change open until implementation and verification are complete.
4. Do not run `openspec init` or `openspec update` as a background setup step: those commands can generate or remove agent skills/commands and touch files outside the repository. Make agent-harness setup a separately reviewed action.
5. Inspect the smallest relevant source surface. Before using Codebase Memory graph evidence, run `mcp-lab --root <MCP-Lab-root> codebase status <workspace-id> --coverage-path <relevant-path> --require-fresh`; reindex if stale. OpenSpec and every other file/process adapter must also use a registered workspace ID, never an arbitrary path. Use source and tests directly whenever the receipt or requested coverage is missing.
6. Use Superpowers skills when they are installed in the selected agent harness. If they are unavailable, follow the corresponding engineering practice directly and never claim that a skill was invoked.

## Safe implementation

- Prefer existing upstream components over new internal implementations.
- Keep one canonical executable MCP tool surface; do not create a parallel registry.
- Use fixed executables and structured argv for subprocesses. Never accept arbitrary shell command strings.
- Reuse `mcp_lab._process.run_bounded_process` for native process supervision; do not create per-adapter selector, timeout or process-group implementations. The shared runner terminates pipe-holding descendants promptly when the native leader exits.
- Reuse `mcp_lab.state.resolve_workspace` for registered-root validation; do not duplicate workspace lookup/path-canonicalization logic in adapters.
- Keep fixed argv, registered-workspace validation, environment allowlists, timeout budgets, output limits and domain-specific error mapping in each adapter.
- Treat `components.load_manifest` as the validated cache boundary; do not re-run schema validation on its returned data. Use `component_install_evidence` when callers need a verified executable and its pinned/installed digests; preserve `component_install_status` for path-only callers.
- Scope file access to explicitly selected workspaces and reject traversal and symlink escapes.
- Keep secrets out of Git, logs, test fixtures and generated artifacts.
- Never add raw Docker socket, unrestricted shell, root or host-network access to the Core.
- Require named operations and explicit confirmation for privileged or destructive infrastructure actions.
- Never claim an install, index, test, deployment or update succeeded without actual evidence.

## Completion and roadmap

A task is complete only with the required tests, a source commit, OpenSpec verification/archive where applicable, and a Beads close record containing the actual commit and verification evidence when the canonical workspace is available. During initial bootstrap, use OpenSpec, Git and passing CI as explicit temporary evidence until Beads and Codebase Memory are operational; never fabricate Beads IDs or index receipts. Restore the full evidence requirement once each component is available.

Update root ROADMAP.md after every project work session. It is a milestone/status view, not a duplicate task tracker.

## Bootstrap caveat

The project-local candidate installer and CLI bootstrap are implemented and unit-tested; they verify pinned archive size/SHA-256, safely extract one allowlisted executable and store versioned receipts without activation. Signed checksum verification, ARM64 execution and actual canonical bootstrap remain pending. Beads 1.3.4 amd64 artifact verification, scratch init/create/dependency/ready/claim/close, and Dolt backup/restore are verified in CI with telemetry disabled. The fixture uses --skip-agents and verifies that AGENTS.md is preserved. The canonical project Beads workspace, ARM64 execution and remote Dolt sync remain pending. OpenSpec 2.3.0 strict validation is verified in CI. The bounded CLI adapter now uses registered workspace IDs and the shared process runner; its scratch archive smoke and hosted qualification remain pending on the current port. Codebase Memory 0.12.1 amd64 fast-index, exact workflow Git SHA, metadata_match coverage, graph search, inbound trace_path and restricted scout MCP STDIO smoke tests are verified in CI. MCP Lab now records the indexed Git SHA, clean-tree state, installed CBM identity and per-path coverage in an atomic receipt under its own `.state/`; `codebase status --require-fresh` fails closed after source or binary changes. A Core-level proxy for enforcing the gate on every agent-facing graph call, signed checksum verification, ARM64, rebuild/restore and managed lifecycle remain pending. Superpowers skill discovery is also pending. Do not fabricate their outputs or completion receipts.
