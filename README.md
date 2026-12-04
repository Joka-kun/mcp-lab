# MCP Lab

**A self-hosted AI infrastructure and software development platform, built around one small MCP Core and mature upstream engineering tools.**

MCP Lab brings two domains into one product:

- **AI Infrastructure:** Linux hosts, Docker, SSH, networking, files, storage, hardware, local AI compute and controlled operations.
- **AI Developer Platform:** task/dependency management, specification-driven development, codebase intelligence, agent engineering skills, Git/GitHub, testing and multi-agent workflows.

The four mandatory Developer Ecosystem components are Beads, OpenSpec, Codebase Memory and Superpowers. MCP Lab integrates and manages their lifecycle; it does not replace their native functionality.

## Current implementation status

The greenfield product architecture and first read-only MCP Core slice are implemented and independently qualified. CI #547 (run 47441682058) and Secret scan #899 (run 47441682162) pass on commit `312193b7a8143631a9a1cfbb725b0f1d4b38deffa755fbbadfffbf715aef72af`: 118 unit tests run (115 passed, 3 environment-specific skips), 16 MCP SDK 1.30.0 STDIO tests, 6 SDK 2.3.0 grouped-facade/transport tests, SDK v2 probe, manifest and lock validation, Linux amd64/arm64 wheel checks, OpenSpec validation, Docker/Compose contracts, container build and runtime image smoke tests. The runtime image exposes exactly two read-only tools (`health`, `capabilities`), is 68,579,461 bytes, and is built from an 87.65 KB context. The image contains no pip module or launchers, Gitleaks binary, migration/candidate scripts or temporary CI probes. Its dependency input has one direct pin (`mcp==2.3.0`) and a 30-package hash-locked transitive closure. The Developer profile installer, Infrastructure capabilities, complete authorization/audit model and end-to-end workflows are **not yet complete**. No production cutover has occurred. The separate Home Lab runtime and all existing host/tunnel configuration remain untouched and outside this product repository.

No production service, tunnel, router, host configuration or existing Home Lab project has been modified as part of this reassessment.

## Target architecture

~~~text
MCP Lab
├── MCP Core                  one canonical MCP server + operator CLI
├── Developer Ecosystem       Beads + OpenSpec + Codebase Memory + Superpowers
├── Infrastructure            narrow, authorized host/Docker/SSH capabilities
├── External Connectors       GitHub and other replaceable integrations
├── Execution Boundaries      scoped subprocesses and optional host helper
└── Lifecycle                 install, config, doctor, update, backup, rollback

AI clients
  ├── ChatGPT                 official OpenAI tunnel-client
  ├── Local agents             MCP STDIO
  └── Other clients            supported MCP transports
~~~

No custom MCP gateway, task database, specification engine, code indexer or agent methodology is planned.

## Mandatory Developer Ecosystem

| Component | Owns | MCP Lab responsibility |
|---|---|---|
| Beads | Tasks, dependencies, blockers and readiness | Pinned installation, project initialization, diagnostics and safe integration |
| OpenSpec | Requirements, changes, specifications and archival | Pinned installation, validation and lifecycle integration |
| Codebase Memory | Repository index, symbols, graph and impact analysis | Scoped installation, index lifecycle and Git-revision freshness checks |
| Superpowers | Agent-side engineering skills and methodology | Version pin, native agent installation guidance and availability checks |

See the [Developer Ecosystem guide](docs/developer-ecosystem.md) and [pinned component manifest](versions/developer-ecosystem.lock.json).

## Product profiles

- **Core:** the MCP server, operator CLI, official tunnel-client and secure configuration.
- **Developer:** Core plus all four mandatory Developer Ecosystem components.
- **Infrastructure:** Core plus explicitly enabled host and infrastructure helpers.
- **Full:** the union of Core, Developer and Infrastructure capabilities.

Profiles are installation/configuration boundaries, not separate products or a reason to create microservices. The Developer profile is a first-class product profile, not an experiment.

## Security principles

- Least privilege and default-deny capability policy.
- No unrestricted shell, root access or unrestricted Docker socket in MCP Core.
- Read-only operations are separate from mutating operations.
- Destructive operations require explicit confirmation.
- Fixed argv, bounded subprocesses, timeouts and output limits.
- Scoped filesystem roots with symlink/path-traversal protection.
- SSH host-key verification and secret isolation.
- Audit evidence for privileged operations.
- No public MCP listener by default; ChatGPT uses the official tunnel-client.

## Documentation

- [Product vision](docs/product-vision.md)
- [Architecture](docs/architecture.md)
- [Developer Ecosystem](docs/developer-ecosystem.md)
- [Ready-made component research](docs/research/ready-made-components.md)
- [Architecture decisions](docs/adr/)
- [OpenSpec change](openspec/changes/greenfield-mcp-lab/)
- [Root roadmap](ROADMAP.md)
- [Pinned Developer Ecosystem versions](versions/developer-ecosystem.lock.json)

The root `ROADMAP.md` is the only current roadmap. Legacy migration notes and the former request log are historical records, not active product requirements.
