# MCP Lab — Quick Start

MCP Lab is a self-hosted platform for autonomous AI development: one MCP Core,
a Host Execution Broker, isolated Docker Workers, and the native developer
ecosystem (Beads, OpenSpec, Superpowers, Codebase Memory) pinned by checksum.

## Requirements

- Linux x86_64 or aarch64 (Windows/macOS work through Docker Desktop; see the
  [platform matrix](INSTALL.md#supported-platforms)).
- Docker Engine with the Compose plugin, daemon running.
- `uv` for the first run only (the wrapper creates a project-local `.venv`;
  nothing is installed globally): `curl -LsSf https://astral.sh/uv/install.sh | sh`.

Set `MCP_LAB_REPOSITORY_URL` to the URL of the repository or fork you trust.

## Install

```bash
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
```

`install` checks the platform and Docker, writes `.env` from `.env.example`
with the detected host values, prepares the state root, builds the pinned
image (component archives are SHA-256 verified during the build), starts
Core + Broker, waits for readiness and runs a component smoke test. It is
idempotent: re-running it repairs or updates the deployment.

If the state root needs root ownership, install uses `sudo` once and tells
you; without sudo it falls back to your own group and the Broker joins it.

## Connect an MCP client

Stdio transport (any MCP client):

```bash
docker compose exec -T mcp mcp-lab server run
```

ChatGPT: run the official [OpenAI tunnel-client](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
on the host with that command as its stdio command, then select the Tunnel ID
in your ChatGPT workspace's custom MCP connection. For a read-only remote
surface use `mcp-lab server run --read-only`.

## Verify and operate

```bash
./mcp-lab status     # layered host/container/component status (JSON)
./mcp-lab doctor     # explained host, state, Docker and service findings
./mcp-lab logs       # deployment logs
```

## Back up and restore

```bash
./mcp-lab backup create          # snapshot into <state-root>/backups, prints the ID
./mcp-lab backup list            # available backups, newest first
./mcp-lab backup verify          # verify the newest backup
./mcp-lab restore <backup-id>    # restore by ID; saves the current state for rollback
```

These are ordinary commands: no manual `chown`/`chmod`, no `.env` or Compose
edits and no full-stack stop. On a Docker deployment the host CLI runs them
inside the Core container so they act as the state owner. See
[BACKUP_RESTORE.md](BACKUP_RESTORE.md).

Full command reference: [INSTALL.md](INSTALL.md) and [CONFIGURATION.md](CONFIGURATION.md).