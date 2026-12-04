# MCP Lab

**A self-hosted AI infrastructure and software development platform, built around one small MCP Core and mature upstream engineering tools.**

MCP Lab is a standalone replacement platform for the legacy Home Lab environment. It is not a wrapper around an installed Home Lab, and it does not depend on that system's project registry, runtime, configuration, inventory or qualification state. The MCP Lab Git repository, its tests, OpenSpec specifications and official upstream documentation are the sources of truth.

MCP Lab brings two domains into one product:

- **AI Infrastructure:** Linux hosts, Docker, SSH, networking, files, storage, hardware, local AI compute and controlled operations.
- **AI Developer Platform:** task/dependency management, specification-driven development, codebase intelligence, agent engineering skills, Git/GitHub, testing and multi-agent workflows.

The four mandatory Developer Ecosystem components are Beads, OpenSpec, Codebase Memory and Superpowers. MCP Lab integrates and manages their lifecycle; it does not replace their native functionality.

## Current implementation status

The greenfield product architecture and first read-only MCP Core slice are implemented. The Core uses the official MCP Python SDK 2.3.0 and exposes exactly two read-only tools: `health` and `capabilities`.

The latest verified baseline is commit `1a80af0`: CI #585 ([run](https://github.com/Joka-kun/mcp-lab/actions/runs/47444265239)) and Secret Scan #940 ([run](https://github.com/Joka-kun/mcp-lab/actions/runs/47444265275)) both passed. CI verified 118 unit tests (115 passed, 3 skipped), 16 MCP SDK 1.30.0 compatibility STDIO tests, 6 SDK 2.3.0 Core contract tests, OpenSpec validation, real STDIO discovery, Docker build/smoke tests and Compose credential/mount isolation. The runtime image measured 68,579,408 bytes; the exact-file Docker build context measured 87.65 kB, with zero synthetic probe files admitted.

The active branch contains follow-up documentation corrections and a new documentation regression test; those follow-up commits have not yet received a fresh CI run. The Developer profile installer, native end-to-end workflows for all four upstream components, Infrastructure capabilities, complete authorization/audit model and clean-room replacement acceptance are **not yet complete**. Current verification is determined by CI for the exact selected Git commit; see [GitHub Actions](https://github.com/Joka-kun/mcp-lab/actions). A production cutover is deliberately deferred until clean installation, feature acceptance, backup/restore and rollback gates pass.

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
- [Deployment](docs/deployment.md)
- [Local agents](docs/local-agents.md)
- [Secrets](docs/secrets.md)
- [Recovery and rollback](docs/recovery-and-rollback.md)
- [Ready-made component research](docs/research/ready-made-components.md)
- [Architecture decisions](docs/adr/)
- [OpenSpec change](openspec/changes/greenfield-mcp-lab/)
- [Root roadmap](ROADMAP.md)
- [Pinned Developer Ecosystem versions](versions/developer-ecosystem.lock.json)

The root `ROADMAP.md` is the only current roadmap. Superseded migration notes are not active product requirements.
