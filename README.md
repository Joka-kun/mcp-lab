# MCP Lab

**A unified, self-hosted platform for MCP services, AI agents, memory, automation and infrastructure operations.**

MCP Lab is one coherent product with shared contracts, a common configuration model, reproducible builds and a single release process.

![CI](https://github.com/Joka-kun/mcp-lab/actions/workflows/ci.yml/badge.svg)
![Secret scan](https://github.com/Joka-kun/mcp-lab/actions/workflows/secrets.yml/badge.svg)

> **Current phase:** the SDK-independent contract core and first stdio backend dispatch slice are implemented and tested. The stable backend-ID / public-tool-route model is defined. The MCP gateway protocol server, Streamable HTTP adapter, tunnel setup wizard and local-agent server remain under implementation; no production tunnel or MCP server has been changed.

## Product principles

- **One product, one repository:** platform capabilities live here as internal modules, not as a directory of unrelated projects.
- **Modular, not fragmented:** begin with a modular monolith; introduce separate processes only when isolation, scaling or fault containment justifies them.
- **Stable public contracts:** backend implementations can change without changing the public tool names, schemas, permissions or ChatGPT connector.
- **Secure by default:** least privilege, explicit tool permissions, no secrets or mutable runtime data in Git.
- **Reproducible:** exact dependency pins, provenance, artifact hashes, compatibility checks and documented rollback.
- **Safe operations:** diagnostics and candidate tests precede changes to live services. Production promotion is explicit and reversible.
- **Observable:** structured logs, health checks, audit events and actionable diagnostics.

## Connection model

The OpenAI tunnel client is the stable edge connection. It binds the existing Tunnel ID and Runtime API Key to one MCP Lab gateway. The gateway routes stable public tool contracts to replaceable MCP backends.

This gives the intended operator workflow:

1. enter the existing Tunnel ID and Runtime API Key once in the local setup wizard;
2. keep the same ChatGPT connector and public tool catalogue;
3. replace an upstream implementation behind its logical backend ID;
4. validate and promote the new backend without creating a new tunnel or changing the connector.

The Runtime API Key remains a local secret reference. It is never stored in Git or pasted into ChatGPT connector settings. See [Tunnel setup](docs/tunnel-setup.md).

## Target architecture

| Area | Responsibility |
|---|---|
| Control plane | Configuration, lifecycle, policy, health aggregation and operator management |
| MCP gateway | Stable public tool catalogue, backend routing, sessions and MCP transports |
| Backend adapters | Replaceable stdio and Streamable HTTP MCP implementations |
| Agent runtime | Agent lifecycle, orchestration, task execution and handoffs |
| Memory and context | Indexing, retrieval, context adapters and freshness checks |
| Tool execution | Permissioned invocation, timeouts, isolation and audit events |
| Integrations | Optional adapters built against stable platform contracts |
| Shared packages | Configuration, API contracts, auth primitives and observability |
| Operations | Bootstrap, inventory, diagnostics, backup and recovery |

The gateway owns the public contract. An upstream backend never gets to silently rename or widen a public tool. See [Architecture](docs/architecture.md) and [ADR 0002](docs/adr/0002-stable-gateway-and-replaceable-backends.md).

## Local agents

MCP is the vendor-neutral interface for local agents:

- stdio is the default and does not open a listening port;
- Streamable HTTP is available for shared local clients and binds to loopback by default;
- all transports share the same contracts and default-deny policy;
- a small CLI provides setup and diagnostics for automation outside MCP.

Any local agent that supports MCP can use the same gateway without a vendor-specific implementation. See [Local agents](docs/local-agents.md).

## Repository layout

~~~text
apps/           Operator-facing applications
services/       Gateway, agent runtime and deployable platform services
packages/       Shared contracts and libraries
integrations/   Optional capability adapters
deploy/         Container and environment definitions
ops/            Bootstrap, diagnostics, backup and recovery
schemas/        Versioned configuration and contract schemas
tests/          Unit, contract, integration and acceptance tests
versions/       Toolchain, dependency and compatibility locks
docs/           Architecture, decisions, roadmap and runbooks
~~~

The initial skeleton is intentionally small. Directories gain implementation only when their boundaries and contracts are clear.

## Version and release policy

A version being the latest upstream release does **not** make it safe for production. We track these states independently: latest stable, installed, candidate, qualified and production active. All production dependencies must be pinned. Binary artifacts are verified with SHA-256; container images use immutable digests. See [Versioning](docs/versioning.md) and [the component lock](versions/stack.lock.json).

## Security

Never commit credentials, API keys, tunnel keys, private certificates, personal data, databases, caches, logs, model weights, build output or mutable service state.

Use environment variables or an approved secret manager. Backend processes receive only an explicit allowlist of non-secret environment variables. Every change is subject to secret scanning and dependency/provenance checks. See [Security](SECURITY.md).

## Development status

- [x] Private repository, CI and secret scanning.
- [x] Immutable tool contracts, deterministic registry and default-deny permission core.
- [x] SDK-independent backend identity and stable public-tool routing contracts.
- [x] Backend transport validation: stdio argv only; HTTPS or loopback HTTP; secret environment forwarding denied.
- [x] Versioned MCP Lab configuration schema and secret-free example.
- [x] Architecture decisions for backend replacement and local-agent interoperability.
- [x] Bounded stdio MCP backend client with initialize, paginated tool discovery and tool calls.
- [x] First gateway dispatch core: route reconciliation, exact permissions, argument validation and output budgets.
- [x] Backend process environment isolation and fail-closed timeout handling.
- [ ] Read-only source/runtime inventory and exact admission manifest.
- [ ] Runtime configuration loader and secure tunnel setup wizard.
- [ ] MCP gateway protocol server and Streamable HTTP backend adapter.
- [ ] Local-agent MCP server and operator CLI.
- [ ] Reproducible candidate release and tested rollback.

## Documentation

- [Roadmap](docs/roadmap.md) — the continuously updated source of project status and next actions.
- [Architecture](docs/architecture.md)
- [Tunnel setup](docs/tunnel-setup.md)
- [Local agents](docs/local-agents.md)
- [Current runtime baseline](docs/architecture/current-runtime-baseline.md)
- [Source admission](docs/source-admission.md)
- [Development](docs/development.md)

## Contributing

Changes should be small, reviewable and covered by tests. See [Contributing](CONTRIBUTING.md) and [Development](docs/development.md). Security issues should be reported privately; do not open public issues containing secrets or exploit details.

---

MCP Lab is an evolving platform. This README describes the intended architecture, not a claim that every target module is already implemented.
