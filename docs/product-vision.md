# MCP Lab — Product Vision

## What we are building

MCP Lab is a modular, self-hosted AI infrastructure and software development platform. It gives AI assistants and autonomous coding agents one secure, coherent way to understand projects, manage engineering work, implement changes, verify results and operate explicitly authorized infrastructure.

Two product domains are equally important.

### A. AI Infrastructure Platform

- Linux computers and servers.
- Docker and application environments.
- Network infrastructure, VPN and SSH.
- Remote hosts, storage and project files.
- Hardware, GPUs and local AI compute.
- Diagnostics, monitoring and controlled operations.

### B. AI Developer Platform

- Task and dependency management.
- Specification-driven development.
- Codebase intelligence and architecture exploration.
- AI engineering methodologies and agent skills.
- Git and GitHub collaboration.
- Testing, verification and code quality.
- Project lifecycle and engineering workflows.
- Multi-agent development coordination.

These are two integrated domains of one product, not unrelated projects.

## Product promise

A user should be able to clone MCP Lab onto their own Linux computer or server, install a chosen profile, provide their own credentials and connect ChatGPT or another MCP client. Their installation must not depend on the developer's IP addresses, hostnames, usernames, SSH keys, Tunnel ID, API keys, router configuration or private project paths.

MCP Lab is intended to replace the entire previously installed Home Lab environment. The replacement must be self-contained: it owns its own runtime, configuration, state, secrets, service lifecycle, diagnostics, developer toolchain, update and recovery flows. It must not require the old system to install, start, register projects, discover tools, connect to clients or manage infrastructure. Any remote machine or network device is an operator-configured target, accessed with credentials supplied for that target.

The product's feature scope is derived from user-approved requirements, this repository's OpenSpec specifications and independently verified upstream contracts. Old runtime files, tool lists, registries, host configuration and deployment snapshots are historical context only. They do not define MCP Lab's API, architecture, tool count or acceptance criteria.

## The four mandatory Developer Ecosystem components

The Developer profile includes and manages:

1. Beads — the only task and dependency authority.
2. OpenSpec — the only specification and change authority.
3. Codebase Memory — the only code structure/index authority.
4. Superpowers — the supported agent-side engineering methodology.

MCP Lab owns integration, access control, lifecycle and evidence. It does not rewrite these projects or replace their native features.

## Target user journey

~~~bash
git clone https://github.com/Joka-kun/mcp-lab.git
cd mcp-lab
./bin/mcp-lab install --profile developer
./bin/mcp-lab doctor
~~~

These are target commands, not a claim that the current branch already implements them.

A first-run setup should:

1. Check Linux architecture, Docker/Compose, disk space and required prerequisites.
2. Explain missing prerequisites and ask before host-level changes.
3. Create project-local state and secrets with restrictive permissions.
4. Install the selected profile from exact version and checksum pins.
5. Initialize Beads and OpenSpec using their native tools.
6. Configure Codebase Memory to the selected project root and index the clean Git revision.
7. Guide Superpowers installation through the user's supported agent plugin manager.
8. Configure ChatGPT through the official tunnel-client if requested.
9. Verify MCP startup, client connectivity and actual Developer Ecosystem workflows.
10. Show health, readiness, version and recovery information.

## Product profiles

- Core — MCP server, operator CLI, secure configuration and ChatGPT tunnel support.
- Developer — Core plus all four mandatory Developer Ecosystem components.
- Infrastructure — Core plus narrowly authorized host/Docker/SSH/network capabilities.
- Full — Core + Developer + Infrastructure.

The profiles share one configuration, authorization, diagnostics, update and recovery model.

## Non-goals

- Preserve old Home Lab architecture or legacy registrar counts.
- Migrate historical runtime snapshots merely for compatibility.
- Build a generic MCP gateway or a custom agent orchestration framework.
- Create parallel task, specification, code intelligence or methodology systems.
- Give MCP Core unrestricted shell, root or Docker socket access.
- Expose host services publicly by default.
- Claim features are complete based on executable presence or source inspection.

## Definition of success

MCP Lab is successful when a clean installation can demonstrate a real end-to-end change: Beads task, OpenSpec requirements, Codebase Memory investigation, Superpowers-guided TDD/review, Git commit, CI verification, OpenSpec archival, Beads completion and a fresh Codebase Memory index tied to the new commit. Infrastructure capabilities must be independently authorized and tested. Installation, upgrade, backup and rollback must be reproducible.
