# Design: Greenfield MCP Lab Platform

## Context

The first product increment must establish a coherent Core without turning logical domains into unnecessary microservices. Upstream systems already own tasks, specifications, code graphs and agent methodology. MCP Lab must own its own installation, workspace registry and runtime metadata without inheriting a legacy host-management service.

## Goals / Non-Goals

**Goals**
- One canonical MCP server and a minimal first-party tool surface.
- A small installed CLI for local operator workflows.
- Native upstream ownership for the four mandatory Developer Ecosystem components.
- Reproducible, architecture-specific component pins and explicit qualification.
- A self-contained installation and control plane that bootstraps and operates without an existing Home Lab or external project registry.
- An explicit MCP Lab-owned workspace registry backed by a local embedded SQLite file.
- Read-only infrastructure first, with privileged operations isolated and confirmed.

**Non-Goals**
- Reimplementing Beads, OpenSpec, Codebase Memory or Superpowers.
- Importing or depending on the old Home Lab runtime, project registry, AI-dev service, APIs or legacy tool catalogue.
- A generic MCP gateway, service mesh, broker, central task database or code graph.
- Automatic host/project discovery or reading project files during workspace registration.
- Arbitrary shell execution, unrestricted root, raw Docker socket access or automatic host registration.

## Technical Approach

- Build one MCP Core with the official MCP Python SDK. The actual server implementation is the sole tool registry.
- Keep a thin local CLI that delegates to the same status, artifact and state functions as the MCP server.
- Verify upstream artifacts against exact pinned byte sizes and SHA-256 digests before installing allowlisted executables.
- Treat the checked-in component manifest as the artifact trust root. A local installation receipt proves the installed bytes still match the original install; it MUST NOT authorize selecting an unpinned old version. The native component entries now carry current and previous exact per-architecture artifact pins. Staging uses only those entries. SQLite stores the active and previous identity, but activation requires explicit confirmation, a matching trusted artifact digest and a passing fixed health probe. Keep the prior verified version until the candidate passes that probe.
- Package the canonical component manifest in the wheel so an installed CLI does not require a source checkout.
- Keep workspace metadata in a small schema-versioned SQLite database using Python's standard library. Store it outside Git under the XDG state directory, with owner-only permissions; use short transactions and no database service.
- Register only operator-selected absolute directories. Canonicalize paths, enforce unique names and paths, and never scan the host or read project contents during registration.
- Invoke Beads, OpenSpec and Codebase Memory through fixed native executables and structured argv in later increments.
- Install Superpowers into supported agent harnesses; do not run it as a service.
- Tie Codebase Memory indexes to exact Git revisions and coverage checks.
- Use official tunnel-client for ChatGPT connectivity after isolated qualification.
- Keep project registration, workspace selection, configuration, component lifecycle, health, audit and recovery inside MCP Lab. Existing host-management systems are neither bootstrap prerequisites nor runtime authorities.

## Security

Native adapters must use explicit workspace cwd, environment allowlists, deadlines, output caps and cancellation. Paths must be confined to selected workspaces with symlink escapes rejected. Caller input must never become a shell command string. Privileged infrastructure operations require named allowlisted actions, a separate least-privilege boundary, explicit confirmation and audit. The local state directory/database must be owned by the current user and have 0700/0600 permissions.

The initial infrastructure increment keeps host and network diagnostics inside the canonical Core and reports only the process-visible namespace, local interfaces, default routes and MCP Lab state storage. Its Docker inventory accepts an explicitly configured SSH context, runs fixed bounded read-only queries and returns a small metadata allowlist; it never falls back to the local Docker context or opens `/var/run/docker.sock`. A Docker SSH context protects transport but forwards the Engine API and is not an operation authorization boundary. The primary Compose deployment has no separate infrastructure profile. The broader typed executor, registered-target registry, audit, confirmation and Docker lifecycle policy are specified in the separate `unified-infrastructure-control-plane` change.

## Risks / Trade-offs

- A small Core and thin CLI limit early capabilities, but avoid premature distributed-system complexity and duplicate registries.
- SQLite adds a tiny local metadata store but avoids a separate database service, network hop and third-party runtime dependency.
- Native CLI adapters require careful process supervision; this is safer and simpler than reimplementing upstream semantics.
- Portable binaries reduce host runtime dependencies but still require per-architecture artifact and rollback tests. The trusted catalog and atomic activation record are implemented; end-to-end live rollback qualification and native ARM64 host tests remain open. Product-image rollback remains the qualified deployment rollback path.
- Codebase Memory is derived state and must be rebuilt or rejected when its indexed revision is stale.

## Migration Plan

The clean product branch starts from main. Legacy code remains in Git history but is not part of the new runtime. No production service or existing tunnel is changed by this proposal. Workspace registration is explicit; importing any legacy registry or workspace metadata is a separate, optional and reviewable operation.
