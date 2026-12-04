# ADR 0010 — Isolated Developer OCI image

- Status: Accepted
- Date: 2026-12-05
- Decision owners: MCP Lab architecture

## Context

MCP Lab has two equal product domains: a small MCP Core and a Developer Environment that integrates Beads, OpenSpec, Codebase Memory and Superpowers.

The first three upstream projects provide native Linux binaries with independent release cycles and artifact hashes. Their combined downloads are substantially larger than the current Core runtime image. Superpowers is different: it is an agent-side plugin/skills framework, not a daemon or runtime binary.

Installing these tools globally on the host would make MCP Lab depend on mutable host state and would not provide a clean-room installation. Putting every tool into the Core image would inflate the default runtime, increase its dependency and attack surface, and couple unrelated update lifecycles. A project-local tool directory is possible, but creates a second installation and permission model to maintain.

## Decision

1. Keep the Core image small and unchanged by Developer-only binaries.
2. Build a dedicated Developer image from the exact Core runtime image.
3. Install only the pinned native Beads 1.3.4, OpenSpec 2.3.0 and Codebase Memory 0.12.1 artifacts into the Developer image.
4. Verify each downloaded archive SHA-256, extract only the declared executable member and check the executable reports the pinned version before the image is accepted.
5. Copy the component lock manifest and full upstream license texts/third-party notices into the Developer image.
6. Make the Developer Compose service opt-in. It runs non-root with a read-only container filesystem, no Docker socket, no tunnel API key and no server secrets. Write access is restricted to the selected project workspace and its project-local state; the project secrets directory is masked.
7. Keep each upstream component independently versioned, updated and rollbackable.
8. Keep Superpowers 7.0.2 agent-native. Install it through the supported agent's native plugin/skills manager. Do not copy its skills into a background service or claim it is installed merely because the source pin exists.
9. Expose read-only Developer profile status and verification commands before adding mutating native adapters.

## Alternatives considered

| Alternative | Decision |
|---|---|
| Put all Developer binaries in the Core image | Rejected: increases Core size and attack surface; couples unrelated update cycles. |
| Install binaries globally on the host | Rejected: depends on mutable host state and violates clean-room independence. |
| Install into a project-local host tool directory | Deferred: workable, but creates another host permission and lifecycle implementation. |
| Run four separate MCP servers behind a custom gateway | Rejected: duplicates session, registry and authorization logic; no measured requirement justifies a gateway. |
| Dedicated Developer OCI image | Selected: reuses the Core runtime, isolates larger binaries, supports pinned reproducible builds and independent updates. |

## Consequences

- The default Core image remains lean and does not contain Beads, OpenSpec or Codebase Memory.
- The Developer image is larger and takes longer to build; that cost is paid only when the Developer profile is selected.
- Docker build cache and pinned artifact hashes make repeated builds reproducible.
- The Developer profile must provide its own image build, status, version verification, backup and rollback checks.
- Superpowers readiness has a separate agent-native acceptance gate and cannot be inferred inside the Developer container.
- Native CLI operations must use fixed arguments, explicit project roots, bounded timeouts/output and per-operation authorization.
- The Developer container must never receive the OpenAI tunnel API key or server credentials.
- Project-specific language runtimes remain separate, versioned toolchain packs; the base Developer image must not become a kitchen-sink build image.

## Acceptance

- Build the Developer image for a supported architecture and verify all three native binary versions.
- Prove the Core image remains free of Developer binaries and dependencies.
- Verify non-root execution, read-only root filesystem, project-scoped write access, secret masking and absence of Docker socket mounts.
- Verify full upstream license texts and the component lock are present in the Developer image.
- Run real Beads, OpenSpec and Codebase Memory workflows.
- Verify Superpowers discovery through each supported agent's native plugin manager.
- Exercise independent component update, backup/restore and rollback.
