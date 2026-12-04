# MCP Lab Roadmap

**Last updated:** 2026-12-04  
**Product:** MCP Lab — self-hosted MCP and AI infrastructure for an individual's own server  
**Canonical repository:** https://github.com/Joka-kun/mcp-lab

This is the canonical product roadmap. Update it whenever a meaningful project decision, implementation milestone, qualification result or release gate changes. Keep planned, implemented, tested and production-active states separate.

## Product goal

MCP Lab must become a finished, reproducible, self-hosted product that the owner can use to replace the current MCP runtime and then share with friends.

A new user should be able to:

1. Clone the repository onto their own Linux server or mini-PC.
2. Run one documented installer command.
3. Enter their own configuration and credentials (including their own OpenAI Tunnel ID/API key if they want the ChatGPT connector).
4. Start the stack in Docker Compose inside the chosen project directory.
5. Connect ChatGPT and/or local agents to the tools they have configured.
6. Diagnose, update, back up and restore the installation without needing the original developer.

The product must not depend on the owner's hostname, IP address, home directory, SSH keys, Tunnel ID, API keys, private network, router, Docker volumes or running Home Lab instance.

## Verified baseline

As of the current main baseline (76a7d572dda37220073c794112bbfc07b1a9a5cbc7cfc7d29ab9fcbd8a96fdad):

- The private repository, module boundaries, version manifests, CI and secret scanning exist.
- The SDK-independent core includes immutable tool contracts, deterministic registration/freeze and exact-match default-deny permission primitives.
- The last recorded CI run passed 20 unit tests, manifest validation, Python compilation, workflow YAML checks and whitespace checks; the secret scan also passed.
- The repository is still a foundation, not a deployable MCP product. The MCP gateway directory and deployment directory contain boundary/documentation placeholders; there is no qualified application image or production installer yet.
- The existing runtime baseline is Python 3.12 / MCP SDK 1.30.0 and exposes two transports over shared tool logic: stdio for the tunnel and a loopback-only Streamable HTTP gateway.
- The current source has 38 registrar entries. The accepted full environment exposes 42 tools; an environment without the optional artifact configuration exposes 41. Registrar count and live tool count are not interchangeable.
- Existing runtime behavior, source and credentials remain outside this repository until reviewed and admitted in small, tested slices.

See [Product vision](docs/product-vision.md), [Architecture](docs/architecture.md), [Deployment](docs/deployment.md), [Current runtime baseline](docs/architecture/current-runtime-baseline.md) and [Ready-made solutions review](docs/research/self-hosted-mcp-solutions.md).

## Release principles

- **One product, one repo:** MCP Lab owns the product contracts, configuration, integration adapters, release and operator experience.
- **Minimal by default:** use a modular monolith and Docker Compose first. Add another service or database only for a demonstrated isolation, reliability or scale requirement.
- **Adopt before building:** prefer maintained, licensed upstream components when they meet the actual contract. Do not wrap two gateways around one another without a concrete reason.
- **Same tool logic across transports:** stdio and Streamable HTTP must use one registry, permission policy and execution path.
- **Portable deployment:** all project-owned runtime state lives under the selected installation directory or an explicitly configured data directory.
- **Secure by default:** no arbitrary shell, root container, unrestricted Docker socket or public unauthenticated listener.
- **No hidden prerequisites:** every tool declares dependencies, credentials, permissions and readiness. Missing optional integrations are reported clearly.
- **Reversible operations:** updates, migrations and cutover require backups, immutable artifacts, health checks and a tested rollback route.
- **No production claims from unit tests alone:** qualify the composed stack on a clean server.

## Milestones

### M0 — Repository foundation and core contracts

**Status: foundation implemented; product not deployable.**

- [x] Create the single MCP Lab repository and define module boundaries.
- [x] Add version, compatibility and GitHub Actions lock manifests.
- [x] Add CI validation and secret scanning.
- [x] Implement immutable tool metadata, deterministic registry/freeze and default-deny permission primitives.
- [x] Record the existing runtime and its two transports, tool-surface counts and known concurrency uncertainty.
- [ ] Complete source, dependency, license and secret inventory for every existing runtime component.
- [ ] Convert the 42-tool baseline into a versioned, machine-readable compatibility fixture.

### M1 — Choose the smallest viable implementation stack

**Status: in progress.**

- [x] Start a comparison of maintained self-hosted MCP runtimes, gateways and container-isolation projects.
- [ ] Compare Docker MCP Gateway and ToolHive against the actual MCP Lab requirements.
- [ ] Decide which capabilities to adopt, which thin adapters to write and which existing code to retire.
- [ ] Confirm the supported protocol revisions, stdio and Streamable HTTP behavior, auth and method guards.
- [ ] Record explicit architecture decisions; reject unnecessary databases, dashboards, proxies and service boundaries.

**Exit gate:** a component decision matrix with license, maintenance, resource, security, portability, test and rollback evidence.

### M2 — Integrated MCP runtime

- [ ] Implement a real MCP server using the selected stable SDK/runtime.
- [ ] Connect the shared tool contracts and permission policy to actual invocation.
- [ ] Provide stdio and loopback Streamable HTTP over the same registry and execution path.
- [ ] Preserve the current runtime's protocol behavior and required tool surface.
- [ ] Implement complete JSON Schema validation, authentication/principal issuance, authorization, bounded execution, cancellation, output limits and secret-safe audit events.
- [ ] Implement the first read-only vertical slice before importing privileged tools.
- [ ] Reproduce and measure concurrent-call behavior instead of assuming an SDK upgrade fixes it.

**Exit gate:** protocol and tool-contract parity tests pass against the captured baseline; negative authorization tests prove denied calls cannot execute.

### M3 — Portable Docker deployment

- [ ] Add a minimal, pinned Docker Compose deployment for the core runtime.
- [ ] Keep the compose project, configuration, data and backups inside the chosen project directory by default.
- [ ] Separate the optional ChatGPT tunnel connector from the core so local agents can use MCP Lab without it.
- [ ] Add an optional, narrowly scoped host-operations bridge only where tools genuinely require host privileges.
- [ ] Do not mount the Docker socket or host root into the core service by default.
- [ ] Define persistent-state ownership, health/readiness checks, resource limits, restart behavior and network exposure.
- [ ] Avoid mandatory PostgreSQL, Redis or Kubernetes until measured requirements justify them.

**Exit gate:** clean install and removal on a disposable Linux VM, with no writes outside documented paths except explicit prerequisites.

### M4 — One-command installation and operator workflow

Target user experience (not implemented yet):

~~~bash
git clone https://github.com/Joka-kun/mcp-lab.git
cd mcp-lab
./mcp-lab install
~~~

- [ ] Installer checks Docker Engine and Compose, supported OS/architecture, disk space, ports and permissions.
- [ ] Installer creates local configuration and secrets with restrictive permissions; secrets never enter Git.
- [ ] Installer asks for optional connector credentials securely and never requires the owner's credentials.
- [ ] Installer starts the stack, waits for health checks and prints exact connection instructions.
- [ ] Provide a small CLI: install, setup, up, status, doctor, logs, update, backup, restore, rollback and down.
- [ ] Make every operation idempotent where possible and explicit before destructive changes.

**Exit gate:** a new user can deploy from a clean supported server using only the published instructions, without developer intervention.

### M5 — Full capability and security qualification

- [ ] Import existing tool capabilities incrementally after source admission, not by bulk-copying a dirty runtime tree.
- [ ] Verify every tool's name, description, schema, behavior, dependencies, credentials, permission and error contract.
- [ ] Full profile exposes the accepted tool surface; optional profiles and missing dependencies are explicit and documented.
- [ ] Run unit, contract, integration, end-to-end, concurrency, negative authorization, secret-leak, path/symlink, timeout/cancellation and recovery tests.
- [ ] Test fresh install, restart, update from previous release, rollback and backup restore.
- [ ] Verify image provenance, immutable digests, dependency/license inventory and multi-architecture claims.
- [ ] Publish a support matrix and known limitations.

**Exit gate:** all declared capabilities are either qualified or clearly marked optional/unavailable; no silent feature loss.

### M6 — Replace the current MCP runtime

- [ ] Create a migration plan with exact source, image, config and data hashes.
- [ ] Back up the current runtime, tunnel profiles, service definitions and state without copying secrets into Git.
- [ ] Deploy MCP Lab side-by-side on a separate port/profile first.
- [ ] Verify all expected tools and both transports against the production baseline.
- [ ] Switch the tunnel only after a fresh health/contract check.
- [ ] Retain a tested rollback to the old runtime and verify it works.
- [ ] Do not modify the router/VPN/Tachyon as part of this MCP cutover.

**Exit gate:** the new repository runtime serves the same required user workflows, and rollback has been rehearsed.

### M7 — Friend-ready release

- [ ] Complete license and third-party notice review.
- [ ] Remove all personal infrastructure assumptions and private operational references.
- [ ] Publish tagged, reproducible images and release notes.
- [ ] Provide a short quick start, configuration reference, security guide, upgrade guide and recovery guide.
- [ ] Test the documented flow on a second, independent server/account.
- [ ] Decide repository visibility only after the security and license review.
- [ ] Collect first-user feedback and fix onboarding friction before declaring v1.0.

**Exit gate:** a person who has never used the owner's Home Lab can deploy and operate their own instance from the repository alone.

## Explicit non-goals for the first release

- Building a general-purpose VPS/PaaS control panel.
- Replacing Docker Compose with Kubernetes.
- Recreating an existing mature MCP gateway, registry or container manager without a proven gap.
- Making every optional third-party integration mandatory.
- Sharing one central MCP instance or credentials between friends.
- Exposing arbitrary root shell or unrestricted host administration to agents.
- Requiring cloud accounts, paid services or a vendor-hosted control plane for the core product.

## Definition of done

MCP Lab is done when a clean server can be provisioned from the repository, all declared tools have verified behavior and permissions, the owner can connect ChatGPT and local agents with their own credentials, and routine operations (status, diagnostics, update, backup, restore and rollback) work without access to the developer's private infrastructure.
