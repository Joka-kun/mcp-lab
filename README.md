# MCP Lab

**One unified MCP runtime and operator CLI for ChatGPT Tunnel and local agents.**

MCP Lab owns the canonical MCP server, its tool modules, tests, configuration and safe deployment workflow. The official OpenAI tunnel-client provides the ChatGPT connection; local agents use standard MCP transports.

![CI](https://github.com/Joka-kun/mcp-lab/actions/workflows/ci.yml/badge.svg)
![Secret scan](https://github.com/Joka-kun/mcp-lab/actions/workflows/secrets.yml/badge.svg)

> **Current phase:** an independent clean-sheet review selected direct binding to one canonical MCP server as the default. PR #1 contains a tested custom-gateway prototype, not a qualified production architecture. Source admission and isolated MCP SDK qualification remain open. No production profile, service, port or router was changed.

## Product principles

- **One product, one repository:** server, tools, configuration, deployment and documentation belong to one coherent solution.
- **Standard protocols first:** use the official MCP SDK and official tunnel-client; do not reimplement JSON-RPC or OpenAI tunnel behavior.
- **Minimum architecture:** one MCP server and a small CLI by default. Separate services require a demonstrated need.
- **Replaceable server binding:** change the local MCP command or URL behind the existing tunnel; retain the Tunnel ID, Runtime API Key reference and ChatGPT connector.
- **Local-agent interoperability:** any MCP-compatible agent connects directly to the same server over stdio or loopback Streamable HTTP.
- **Safe operations:** source admission, tests, health checks, backup and rollback precede production changes.
- **Secrets stay local:** no keys, private certificates or mutable runtime state in Git.

## Connection model

~~~text
ChatGPT connector
       |
OpenAI Tunnel service
       |
official tunnel-client
       | main / stdio
       v
one canonical MCP Lab server
       ^
       |
local MCP agents (stdio or loopback Streamable HTTP)
~~~

Normal ChatGPT setup uses the Tunnel ID and Runtime API Key. The key stays local as an env/file reference. No Organization ID, Admin API Key or manually assembled HTTP headers are required for the stdio tunnel path.

The tunnel-client can bind its main channel to an MCP command or URL. Replacing the server changes that local binding; it does not require a new Tunnel ID or ChatGPT connector. The tool catalogue may change with the replacement server.

See [Tunnel setup](docs/tunnel-setup.md).

## Target architecture

| Component | Responsibility |
|---|---|
| MCP server | Canonical tool catalogue, schemas, application logic and MCP protocol |
| OpenAI tunnel-client | Tunnel authentication, polling, response delivery and transport binding |
| Operator CLI | Safe setup, doctor, config validation, status, local-agent snippets and rollback |
| Local agents | Standard MCP clients; no vendor-specific server implementation |
| Deployment | systemd lifecycle, health/readiness, resource controls and recovery |

A separate gateway/facade is conditional. Add it only if stable public tool names across incompatible backend implementations or concurrent multi-server aggregation is demonstrated as a real requirement. See [Architecture](docs/architecture.md) and [ADR 0004](docs/adr/0004-direct-mcp-binding.md).

Agent orchestration, memory, generic tool-execution services, database, Redis, multi-tenant UI and distributed infrastructure are deferred until concrete workflows justify them.

## Repository status

- [x] Private unified repository, CI and secret scanning.
- [x] Initial contracts, configuration and custom stdio gateway prototype in PR #1.
- [x] 75 unit tests pass on the last qualified prototype commit.
- [x] Independent clean-sheet architecture review and direct-binding baseline.
- [ ] Exact source admission for the existing runtime.
- [x] Isolated MCP SDK 2.3.0 POC over in-process, stdio and Streamable HTTP; modern protocol and tool schema verified.
- [ ] Full 42-tool contract qualification against the current runtime.
- [ ] Thin operator CLI over official tunnel-client init/doctor/run.
- [ ] Direct local-agent parity over stdio and loopback Streamable HTTP.
- [ ] Performance, failure-recovery and rollback qualification.

The gateway prototype is retained for comparison. It is not production-qualified and is not the selected default architecture.

## Documentation

- [Roadmap](docs/roadmap.md) — canonical, updated on every project request.
- [Independent clean-sheet review](docs/architecture/independent-clean-sheet-review.md)
- [Architecture](docs/architecture.md)
- [Current runtime baseline](docs/architecture/current-runtime-baseline.md)
- [Tunnel setup](docs/tunnel-setup.md)
- [Local agents](docs/local-agents.md)
- [Source admission](docs/source-admission.md)
- [Development](docs/development.md)

## Development

Changes must be small, reviewable and covered by tests. Production profile, services, ports and router configuration are outside repository-only development. A production migration requires a separate explicit plan and approval.
