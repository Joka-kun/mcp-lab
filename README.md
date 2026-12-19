<p align="center">
  <img src="docs/assets/mcp-lab.svg" width="960" alt="MCP Lab — self-hosted AI developer platform">
</p>
<p align="center">
  <a href="README.md"><strong>English</strong></a> ·
  <a href="docs/locales/README.ru.md">Русский</a> ·
  <a href="docs/locales/README.es.md">Español</a> ·
  <a href="docs/locales/README.zh-CN.md">简体中文</a>
</p>
<p align="center">
  <img src="https://img.shields.io/badge/version-0.3.0-247b80" alt="Version 0.3.0">
  <img src="https://img.shields.io/badge/MCP-interface%2016-4477aa" alt="MCP interface 16">
  <img src="https://img.shields.io/badge/license-MIT-64748b" alt="MIT license">
</p>

MCP Lab is a standalone, self-hosted control plane for AI coding agents and
infrastructure. It connects a single MCP catalog to native engineering tools,
isolated verification and explicit operator approval.

## Quick start

Use Git and Linux Docker Engine with Compose for the Rust runtime.
Set `MCP_LAB_REPOSITORY_URL` to the URL of the repository or fork you trust.

```bash
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
docker compose ps
```

Installation prepares local state, builds checksum-verified components and starts
Core, Broker and the integration service. Review the [installation guide](INSTALL.md) before installing.
For an existing deployment, follow the [upgrade guide](UPGRADE.md).

Connect a trusted stdio MCP client to the following command.

```bash
docker compose exec -T mcp mcp-lab server run --live-read-only
```

The default read-only connection exposes `lab_status`, `workspace_list`, `project_list`, `infrastructure_targets` and `dev_test_profiles`. The last tool lists only operator-approved profile IDs and defaults; an absent or invalid profile configuration is rejected.
`infrastructure_targets` lists typed registry grants, excludes disabled targets by default and never returns credential references.
The [workspace observer](INSTALL.md#workspace-observer) also checks Beads and OpenSpec metadata, migration receipts and dependencies before unregistering a workspace.
A fresh install creates a private SQLite registry. Workspace and project lists start empty.
Writable access is an explicit operator choice. Review the [configuration](CONFIGURATION.md)
before enabling it.
The application runs on Rust. Shell scripts bootstrap Docker. The shared CI checks run without Python.

The [integration service](docs/mcp-workflow.md#automatic-project-integration-in-the-rust-preview)
combines two to eight approved Worker results on a common project HEAD.
It checks the proposed Git tree every 30 seconds. Running the project's
test profile and approving the combined result remain separate steps.

Use [AGENTS.md](AGENTS.md) for this repository or the
[portable agent template](docs/templates/AGENTS.md) in other projects.
The full workflow below remains a migration target.

## Platform scope

| Area | Capabilities |
| --- | --- |
| Agent navigation | Workspace context, task dependencies, verified code search and source access |
| Continuity | Private sessions, leases, checkpoints and recovery across chats |
| Engineering | Beads tasks, OpenSpec requirements, Superpowers skills and Codebase Memory |
| Delivery | Isolated checks, independent review, exact-tree publication and integration |
| Operations | Scoped infrastructure, backups, diagnostics and owner-confirmed updates |

Core enforces access profiles. Broker supervises isolated workers. Production
updates use a separately configured private owner connection and require an
explicit plan and confirmation. No external host-management platform is required.

## Documentation

| Start here | Operate | Develop |
| --- | --- | --- |
| [Quick start](QUICKSTART.md) | [Configuration](CONFIGURATION.md) | [Architecture](docs/architecture.md) |
| [Installation](INSTALL.md) | [Upgrade](UPGRADE.md) | [Agent navigation](docs/agent-navigation.md) |
| [Reference](docs/reference.md) | [Backup and restore](BACKUP_RESTORE.md) | [MCP workflow](docs/mcp-workflow.md) |
| [Troubleshooting](TROUBLESHOOTING.md) | [Private updates](docs/self-update.md) | [CI and delivery](docs/ci-cd.md) · [Release and privacy](docs/publication.md) |

See the [changelog](CHANGELOG.md) for release details and the
[roadmap](ROADMAP.md) for outstanding work. Translated guides cover onboarding
and operations. The English reference is authoritative for detailed contracts.

## Contributing

Contributions and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md)
and [SECURITY.md](SECURITY.md). Maintainers control merges and production updates.
