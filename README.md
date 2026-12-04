# MCP Lab

**A unified, self-hosted platform for MCP services, AI agents, memory, automation and infrastructure operations.**

MCP Lab is one coherent product with shared contracts, a common configuration model, reproducible builds and a single release process. The goal is that an operator can deploy an independent copy on their own server and manage it without access to the developer's private infrastructure.

![CI](https://github.com/Joka-kun/mcp-lab/actions/workflows/ci.yml/badge.svg)
![Secret scan](https://github.com/Joka-kun/mcp-lab/actions/workflows/secrets.yml/badge.svg)

> **Current phase:** repository foundation and SDK-independent core contracts are implemented. The integrated MCP runtime, portable Docker deployment, installer and production release are not complete yet. The current external MCP runtime remains unchanged until MCP Lab passes the full compatibility and rollback gates.

## Product goal

A friend should be able to clone this repository onto their own Linux server, run one documented installer command, enter their own credentials, and get a working MCP instance with the tools they have configured.

The target first-run experience is:

~~~bash
git clone https://github.com/Joka-kun/mcp-lab.git
cd mcp-lab
./mcp-lab install
~~~

**This command is a product target, not an implemented installer yet.** See [Product vision](docs/product-vision.md) and [Roadmap](ROADMAP.md) for the actual delivery gates.

Each installation belongs to its operator. It must not depend on the original developer's username, paths, hostnames, IP addresses, SSH keys, Tunnel ID, API keys, router, private network or Home Lab services.

## Product principles

- **One product, one repository:** platform capabilities live here as internal modules, not as a directory of unrelated projects.
- **Modular, not fragmented:** begin with a modular monolith; introduce separate processes only when isolation, scaling or fault containment justifies them.
- **Adopt before building:** use maintained upstream components for container lifecycle, protocol handling and other solved problems when they pass our contracts.
- **Secure by default:** least privilege, explicit tool permissions, no secrets or mutable runtime data in Git.
- **Reproducible:** exact dependency pins, provenance, artifact hashes, compatibility checks and documented rollback.
- **Safe operations:** diagnostics and candidate tests precede changes to live services. Production promotion is explicit and reversible.
- **Observable:** structured logs, health checks, audit events and actionable diagnostics.
- **Portable:** Docker Compose is the initial deployment target; project configuration, data and backups stay in the operator's chosen installation directory by default.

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

The default installation should stay small: one core runtime plus optional connector or host-operations components only when enabled. PostgreSQL, Redis, Kubernetes and a permanent web dashboard are not v1 requirements without measured need.

See [Architecture](docs/architecture.md), [Deployment](docs/deployment.md), [Current runtime baseline](docs/architecture/current-runtime-baseline.md), [Source admission](docs/source-admission.md) and [Ready-made solutions review](docs/research/self-hosted-mcp-solutions.md).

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
ROADMAP.md      Canonical product roadmap
~~~

The initial skeleton is intentionally small. Directories gain implementation only when their boundaries and contracts are clear.

## Existing runtime compatibility target

The current external runtime is recorded in [Current runtime baseline](docs/architecture/current-runtime-baseline.md). It uses shared tool logic through stdio and a loopback-only Streamable HTTP gateway. The source registry has 38 registrar entries and the accepted full environment exposes 42 tools (41 when the optional artifact environment is absent).

These are migration acceptance facts, not a claim that the tools have already been ported into MCP Lab. Every capability must be admitted, mapped and tested before production cutover.

## Version and release policy

A version being the latest upstream release does **not** make it safe for production. We track these states independently: latest stable, installed, candidate, qualified and production active. All production dependencies must be pinned. Binary artifacts are verified with SHA-256; container images use immutable digests. See [Versioning](docs/versioning.md) and [the component lock](versions/stack.lock.json).

## Security

Never commit credentials, API keys, tunnel keys, private certificates, personal data, databases, caches, logs, model weights, build output or mutable service state.

Each operator supplies their own credentials. Optional integrations must report missing dependencies clearly. The core service must not receive unrestricted host root or the Docker socket by default. See [Security](SECURITY.md).

## Development status

- [x] Private repository created.
- [x] Initial product direction and module boundaries defined.
- [x] Version and compatibility manifests added.
- [x] CI manifest validation and unit tests passing.
- [x] Gitleaks secret scan passing.
- [x] Immutable tool contracts, deterministic registry and default-deny permission core implemented.
- [x] Self-hosted product goal and initial ready-made component review documented.
- [ ] Complete source, license, dependency and secret inventory.
- [ ] Select and implement the integrated MCP runtime.
- [ ] Preserve the full tool and dual-transport compatibility contract.
- [ ] Build portable Docker Compose deployment and one-command installer.
- [ ] Qualify fresh install, update, backup, restore and rollback on a clean server.
- [ ] Replace the current MCP runtime only after side-by-side acceptance.

## Contributing

Changes should be small, reviewable and covered by tests. See [Contributing](CONTRIBUTING.md) and [Development](docs/development.md). Security issues should be reported privately; do not open public issues containing secrets or exploit details.

---

MCP Lab is an evolving platform. This README describes the intended product and the verified implementation state separately.
