# MCP Lab — Product Vision

## One sentence

MCP Lab is a self-hosted, one-command-deployable MCP platform that gives an individual control of their own tools, agents and infrastructure on their own server.

## Who it is for

The first user is the owner of a Linux server, mini-PC or VPS who wants a ready-to-run MCP environment without manually assembling Python environments, MCP servers, tunnel clients, systemd units, Docker services and credentials.

The second user is a friend or colleague who receives the GitHub repository and should be able to deploy an independent copy without knowing how the original developer's Home Lab is built.

Each installation belongs to its operator. The product is not a shared hosted service and does not depend on the developer's accounts or network.

## Primary user journey

The target interface is:

~~~bash
git clone https://github.com/Joka-kun/mcp-lab.git
cd mcp-lab
./mcp-lab install
~~~

The installer should:

1. Check supported Linux distribution, CPU architecture, Docker Engine/Compose, disk space, permissions and required ports.
2. Offer to install missing prerequisites only after explaining the changes and asking for confirmation.
3. Create a local configuration file with owner-only permissions and generated random secrets.
4. Ask for the operator's own credentials. OpenAI Tunnel ID/API key are optional and used only when the operator wants the ChatGPT tunnel connection.
5. Let the operator select a profile, with a full profile for all supported tools and smaller profiles for constrained hosts.
6. Pull or build pinned artifacts, start the Compose project and wait for readiness.
7. Run a real MCP health and tool-list check, then show exact ChatGPT and local-agent connection instructions.

This is the desired interface, not a claim that the installer already exists.

## Product boundaries

### Core runtime

Owns MCP protocol handling, tool discovery, schema validation, authorization, execution limits, cancellation and audit metadata. It is the only source of tool behavior.

### Optional connector

The OpenAI tunnel client is a connector, not the platform itself. It must use the operator's own Tunnel ID and Runtime API key. The core must also work without it for local MCP clients.

### Host operations

Tools that need host access must use an explicit, narrow host bridge or another reviewed mechanism. The core container must not receive unrestricted host root, the host home directory or the Docker socket by default. Every privileged action needs a declared capability, audit record and negative authorization test.

### Integrations

GitHub, files, Beads, memory, local agents and other capabilities are adapters with explicit dependencies and credentials. An adapter may be disabled when its prerequisites are absent, but the operator must be told exactly why and how to enable it.

### Operations

A small CLI and Docker Compose are the default operator interface. A permanent web dashboard is not a v1 requirement. Diagnostics should be read-only; updates and destructive operations must be explicit and reversible.

## Deployment model

- One installation directory selected by the operator.
- Docker Compose as the initial deployment substrate.
- A minimal core service; optional connector and host-operations services only when enabled.
- Project-local configuration, data and backup directories by default.
- Immutable image digests and pinned dependencies for releases.
- Health/readiness endpoints and structured, secret-safe logs.
- No mandatory PostgreSQL, Redis, Kubernetes or external SaaS dependency for a single-user installation.
- Local stdio and loopback Streamable HTTP share one tool registry and authorization path.
- Public HTTP exposure is opt-in and requires a documented TLS/authentication posture.

## Portability rules

Never bake in:

- the developer's username, home path, hostname, IP address or LAN subnet;
- SSH keys, known_hosts, Tunnel ID, Runtime API key, GitHub token or other secrets;
- a fixed installation directory;
- a specific router, VPN, Tachyon configuration or private service address;
- assumptions that the target machine already has the developer's tools or data.

All host paths and service addresses must be configuration values with validated defaults. Every optional dependency must be detected and reported.

## Full tool availability

The current production baseline has 38 registrar entries and an environment-dependent surface of 42 tools (41 without the optional artifact environment). These counts are compatibility facts, not a guarantee that every external integration works without credentials.

The product's full profile should expose every supported tool with the same stable contract. For each tool, document:

- identifier, description and input schema;
- required capability and default permission;
- external services, packages and host facilities required;
- credentials and secret source;
- timeout, output limit and cancellation behavior;
- safe/unsafe operations and read-only alternatives;
- deterministic error when a prerequisite is missing.

The UI/CLI and doctor command must show capability readiness. Missing credentials must never silently remove or fake a tool.

## Security model

- Default deny; explicit capability grants.
- Authentication establishes a principal; authorization checks the exact capability.
- Secrets are created locally, never committed, never printed in logs and never passed in process arguments where avoidable.
- No arbitrary shell tool in the default profile.
- No unrestricted Docker socket or privileged container by default.
- Network listeners bind to loopback/private interfaces by default.
- Host operations are separated from ordinary tool execution and independently auditable.
- Backup files containing secrets are encrypted or exclude secrets by default.
- Updates verify provenance and immutable digests; rollback uses the previous known-good artifact.

## What MCP Lab is not

MCP Lab is not a generic hosting panel, a replacement for every Docker management product, a SaaS account, or a copy of the developer's Home Lab. It packages a coherent set of useful MCP capabilities into a simple, portable, secure self-hosted product.
