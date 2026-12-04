# Design: Greenfield MCP Lab Platform

## Context

The first product increment must establish a coherent Core without turning logical domains into unnecessary microservices. Upstream systems already own tasks, specifications, code graphs and agent methodology.

## Goals / Non-Goals

**Goals**
- One canonical MCP server and a minimal first-party tool surface.
- Native upstream ownership for the four mandatory Developer Ecosystem components.
- Reproducible, architecture-specific component pins and explicit qualification.
- A self-contained installation and control plane that bootstraps and operates without an existing Home Lab or external project registry.
- Read-only infrastructure first, with privileged operations isolated and confirmed.

**Non-Goals**
- Reimplementing Beads, OpenSpec, Codebase Memory or Superpowers.
- Importing or depending on the old Home Lab runtime, project registry, AI-dev service, APIs or legacy tool catalogue.
- A generic MCP gateway, service mesh, broker, central task database or code graph.
- Arbitrary shell execution, unrestricted root, raw Docker socket access or automatic host registration.

## Technical Approach

- Build one MCP Core with the official MCP Python SDK. The actual server implementation is the sole tool registry.
- Expose only read-only status and component-inventory tools in the first increment.
- Invoke Beads, OpenSpec and Codebase Memory through fixed native executables and structured argv in later increments.
- Install Superpowers into supported agent harnesses; do not run it as a service.
- Pin exact release artifacts and SHA-256 values for Linux amd64 and arm64.
- Validate OpenSpec changes with the pinned standalone CLI in CI.
- Tie Codebase Memory indexes to exact Git revisions and coverage checks.
- Use official tunnel-client for ChatGPT connectivity after isolated qualification.
- Keep project registration, workspace selection, configuration, component lifecycle, health, audit and recovery inside MCP Lab. Existing host-management systems are neither bootstrap prerequisites nor runtime authorities.

## Security

Native adapters must use explicit workspace cwd, environment allowlists, deadlines, output caps and cancellation. Paths must be confined to selected workspaces with symlink escapes rejected. No caller input may become a shell command string. Privileged infrastructure operations require named allowlisted actions, a separate least-privilege boundary, explicit confirmation and audit.

## Risks / Trade-offs

- A small Core limits early capabilities, but avoids premature distributed-system complexity.
- Native CLI adapters require careful process supervision; this is safer and simpler than reimplementing upstream semantics.
- Portable binaries reduce host runtime dependencies but still require per-architecture artifact and rollback tests.
- Codebase Memory is derived state and must be rebuilt or rejected when its indexed revision is stale.

## Migration Plan

The clean product branch starts from main. Legacy code remains in Git history but is not part of the new runtime. No production service or existing tunnel is changed by this proposal.
