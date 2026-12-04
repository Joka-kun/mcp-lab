# Deployment

## Current state

MCP Lab is at the foundation stage. It does not yet contain a production MCP application image, a qualified Docker Compose stack or an implemented installer. The existing external MCP runtime remains in service until a replacement has passed compatibility, security, clean-install and rollback acceptance.

## Product target

The first release is a single-operator, single-host installation using Docker Engine and Docker Compose v2.

The intended user flow is:

~~~bash
git clone https://github.com/Joka-kun/mcp-lab.git
cd mcp-lab
./mcp-lab install
~~~

This is a target interface, not an available command yet. The installer will be implemented and documented only after the runtime service graph and trust boundaries are tested.

## Deployment principles

- The operator chooses the installation directory.
- Docker Compose is the initial service manager; no Kubernetes is required.
- The default stack is minimal: MCP Lab core plus only explicitly enabled optional services.
- The OpenAI tunnel client is optional and uses the operator's own Tunnel ID and Runtime API key.
- Local agents must be able to connect without the OpenAI tunnel.
- stdio and Streamable HTTP use the same tool registry and authorization policy.
- Public HTTP exposure is opt-in. The default listener is loopback/private and requires authentication.
- Project configuration, state and backups stay under the selected project directory by default.
- No mandatory PostgreSQL, Redis or external SaaS service for a single-user installation.
- The core container runs as a non-root user and receives no unrestricted Docker socket or host-root mount.
- Host-management capabilities use a separate, narrowly scoped helper only when enabled.

## Installer responsibilities

The future installer/CLI should provide:

- host, OS, architecture, Docker and Compose preflight;
- explicit prerequisite installation with user confirmation;
- secure local configuration and secret generation;
- optional connector and integration setup;
- Compose profile selection;
- image provenance/digest verification;
- startup, readiness and real MCP tools/list verification;
- clear connection instructions for ChatGPT and local agents.

## Operator commands

The target CLI should support:

| Command | Behavior |
|---|---|
| install | Preflight, setup and initial deployment |
| setup | Create/update local configuration and secrets |
| up | Start or reconcile the Compose stack |
| status | Show service and integration readiness |
| doctor | Run read-only diagnostics and MCP contract checks |
| logs | Show sanitized service logs |
| update | Back up state, verify and apply a pinned release |
| backup | Create a consistent backup |
| restore | Restore a selected backup after explicit confirmation |
| rollback | Return to the previous known-good release |
| down | Stop the stack without deleting persistent state |

These commands are design targets, not implemented features.

## State and secrets

- Keep environment files out of Git and set owner-only permissions.
- Generate per-installation secrets; never reuse the developer's tokens.
- Never put credentials in command-line arguments, logs, images or committed configuration.
- Define exactly which state is persistent and how it is backed up.
- Backups exclude secrets by default or encrypt them with a separate operator-controlled key.
- Validate free disk space and backup integrity before upgrade or restore.

## Qualification requirements

Before calling a deployment production-ready, test on a clean disposable server:

1. Fresh install from the repository with no developer-specific files.
2. Start, restart and reboot recovery.
3. ChatGPT tunnel connection using test credentials, if enabled.
4. Local-agent connection without the tunnel.
5. Full-profile tool list and representative read-only and write-capability tests.
6. Missing credentials/dependencies and clear readiness reporting.
7. Unauthorized calls, path traversal, symlink and secret-leak negative tests.
8. Update from the previous release and rollback to it.
9. Backup and restore of all persistent state.
10. Removal without deleting user data unless explicitly requested.

## Production cutover

Repository admission does not authorize deployment. Replacing the current MCP requires a separate plan with exact target, backup, runtime identity, source and image hashes, health checks, owner approval, rollback trigger and post-cutover verification.

The new stack must first run side-by-side on a separate port/profile. Switch the tunnel only after the full tool/transport contract passes and rollback has been rehearsed. Router, VPN and Tachyon changes are outside the MCP cutover.
