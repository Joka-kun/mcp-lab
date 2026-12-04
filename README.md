# MCP Lab

**A unified, self-hosted platform for MCP services, AI agents, memory, automation and infrastructure operations.**

MCP Lab is one coherent product with shared contracts, a common configuration model, reproducible builds and a single release process.

![CI](https://github.com/Joka-kun/mcp-lab/actions/workflows/ci.yml/badge.svg)
![Secret scan](https://github.com/Joka-kun/mcp-lab/actions/workflows/secrets.yml/badge.svg)

> **Current phase:** foundation and architecture are published; CI and secret scanning pass. The first SDK-independent core is implemented. Application source integration is not yet complete and remains incremental, reviewed and non-destructive.

## Product principles

- **One product, one repository:** platform capabilities live here as internal modules, not as a directory of unrelated projects.
- **Modular, not fragmented:** begin with a modular monolith; introduce separate processes only when isolation, scaling or fault containment justifies them.
- **Secure by default:** least privilege, explicit tool permissions, no secrets or mutable runtime data in Git.
- **Reproducible:** exact dependency pins, provenance, artifact hashes, compatibility checks and documented rollback.
- **Safe operations:** diagnostics and candidate tests precede changes to live services. Production promotion is explicit and reversible.
- **Observable:** structured logs, health checks, audit events and actionable diagnostics.

## Target architecture

| Area | Responsibility |
|---|---|
| Control plane | Configuration, lifecycle, policy and operator management |
| MCP gateway | Server registration, tool discovery, sessions, transports and access policy |
| Agent runtime | Agent lifecycle, orchestration, task execution and handoffs |
| Memory and context | Indexing, retrieval, context adapters and freshness checks |
| Tool execution | Permissioned invocation, timeouts, isolation and audit events |
| Integrations | Optional adapters built against stable platform contracts |
| Shared packages | Configuration, API contracts, auth primitives and observability |
| Operations | Bootstrap, inventory, diagnostics, backup and recovery |

See [Architecture](docs/architecture.md), [Current runtime baseline](docs/architecture/current-runtime-baseline.md), [Source admission](docs/source-admission.md) and [Development](docs/development.md).

## Repository layout

~~~text
apps/           Operator-facing applications
services/       Deployable platform services
packages/       Shared contracts and libraries
integrations/   Optional capability adapters
deploy/         Container and environment definitions
ops/            Bootstrap, diagnostics, backup and recovery
tests/          Unit, contract, integration and acceptance tests
versions/       Toolchain, dependency and compatibility locks
docs/           Architecture, decisions and runbooks
~~~

The initial skeleton is intentionally small. Directories gain implementation only when their boundaries and contracts are clear.

## Version and release policy

A version being the latest upstream release does **not** make it safe for production. We track these states independently: latest stable, installed, candidate, qualified and production active. All production dependencies must be pinned. Binary artifacts are verified with SHA-256; container images use immutable digests. See [Versioning](docs/versioning.md) and [the component lock](versions/stack.lock.json).

## Security

Never commit credentials, API keys, tunnel keys, private certificates, personal data, databases, caches, logs, model weights, build output or mutable service state.

Use environment variables or an approved secret manager. Every change is subject to secret scanning and dependency/provenance checks. See [Security](SECURITY.md).

## Development status

- [x] Private repository created.
- [x] Initial product direction and module boundaries defined.
- [x] Version and compatibility manifests added.
- [x] CI manifest validation and unit tests passing.
- [x] Gitleaks secret scan passing.
- [x] Immutable tool contracts, deterministic registry and default-deny permission core implemented.
- [ ] Read-only source/runtime inventory complete.
- [ ] First integrated runtime slice and end-to-end acceptance suite.
- [ ] First reproducible candidate release.

## Contributing

Changes should be small, reviewable and covered by tests. See [Contributing](CONTRIBUTING.md) and [Development](docs/development.md). Security issues should be reported privately; do not open public issues containing secrets or exploit details.

---

MCP Lab is an evolving platform. This README describes the intended architecture, not a claim that every target module is already implemented.
