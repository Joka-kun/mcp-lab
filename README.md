# MCP Lab

**One canonical MCP server, one small operator CLI, the official OpenAI tunnel-client, and standard MCP access for local agents.**

MCP Lab is deliberately simple. It does not reimplement MCP, JSON-RPC or the OpenAI tunnel protocol.

## Architecture

~~~text
ChatGPT connector
       |
OpenAI Secure MCP Tunnel
       |
official tunnel-client
       | stdio
       v
one MCP Lab server and its tool modules
       ^
       |
local MCP agents (stdio; SSH stdio for another host)

mcp-lab CLI -> setup, doctor, server selection, agent config, service and migration
~~~

- MCP server: owns tools, schemas and application logic.
- OpenAI tunnel-client: owns Tunnel ID authentication, polling, response delivery and ChatGPT transport.
- mcp-lab CLI: stores a small local config and wraps the official CLI.
- Local agents: connect directly to the same MCP server using standard MCP stdio.
- Optional systemd user service: supervises the tunnel-client process.

There is no custom gateway, agent runtime, database, Redis, message broker or second tool registry in the initial architecture.

## Quick start

After the runtime has been imported:

~~~bash
./bin/mcp-lab install
./bin/mcp-lab verify --expected-count 41  # use 42 when the optional artifact tool is enrolled
./bin/mcp-lab setup --tunnel-id tunnel_0123456789abcdef0123456789abcdef
./bin/mcp-lab tunnel doctor
./bin/mcp-lab service install
~~~

The setup command asks for the Runtime API Key through a hidden prompt. It stores the key locally with mode 0600; the JSON config stores only a file reference. The Tunnel ID is entered once. The ChatGPT connector is configured once in ChatGPT settings using that same Tunnel ID.

Before enabling a new tunnel process, stop the old process for the same Tunnel ID. Stdio supports one active tunnel-client instance per Tunnel ID.

## One-command runtime migration

Run this on the mini-PC, where the canonical source tree is available. The private repository requires GitHub authentication.

~~~bash
git clone --branch feat/lean-runtime-migration https://github.com/Joka-kun/mcp-lab.git ~/mcp-lab && cd ~/mcp-lab

# Read-only preflight: source parity, toolchain, syntax and Gitleaks
./bin/mcp-lab migrate-home-lab

# Apply only after the preflight passes
./bin/mcp-lab migrate-home-lab --apply --install --publish
~~~

The migration runs the existing deployment selector's read-only --check, verifies the reviewed selector/server/dependency hashes and collision rule, copies only the 56 selected Python modules, scans the staged snapshot with Gitleaks, compiles every module, creates an isolated .venv, syncs pinned dependencies, then performs a read-only MCP initialize/tools/list check (41 or 42 tools), writes the exact tool names and input schemas to runtime/TOOL-CATALOGUE.json, and scans that snapshot with Gitleaks before committing and pushing runtime files. A failed protocol check leaves the source untouched and prevents publication.

It does not stop or replace the current server, modify tunnel profiles, change systemd services, delete source files, or migrate project indexes/state. Project identities and indexes are rebuilt only after the new runtime is accepted.

## Replace the MCP server later

Change only the local server argv:

~~~bash
./bin/mcp-lab server set --command "/opt/another-mcp/.venv/bin/python /opt/another-mcp/server.py"
./bin/mcp-lab tunnel doctor
systemctl --user restart mcp-lab-tunnel.service
~~~

server set launches the candidate and checks MCP initialize/tools/list before saving the new binding. If it fails, the existing config remains unchanged. This check calls no tools; any business-specific read-only smoke tests are a separate acceptance step. The Tunnel ID, Runtime API Key reference and ChatGPT connector remain unchanged.

## Local agents

Generate a standard MCP stdio configuration:

~~~bash
./bin/mcp-lab agent config
~~~

The generated local entry launches the stable `mcp-lab server run` wrapper, not the current server executable. Replacing `server.command` therefore does not require updating local-agent configuration. The wrapper also fixes the working directory.

For an agent running on the desktop, generate an SSH stdio configuration:

~~~bash
./bin/mcp-lab agent config --ssh-target core@192.168.2.100 --remote-root /home/core/mcp-lab
~~~

Any MCP-compatible client can launch the server over stdio. The agent does not need the OpenAI tunnel or its API key. The SSH option lets a desktop client launch the same server on the mini-PC without opening an HTTP port.

## Safety

- Runtime API keys are never stored in Git, config JSON or command-line literals.
- Existing tunnel profiles are not overwritten by MCP Lab.
- The migration is copy-only and requires source/deployment parity.
- No production service or router changes are made by repository development.
- The old custom gateway prototype remains in PR #1 for history and is not the target architecture.

## Documentation

- Roadmap: docs/roadmap.md
- Architecture: docs/architecture.md
- Current runtime baseline: docs/architecture/current-runtime-baseline.md
- Tunnel setup: docs/tunnel-setup.md
- Local agents: docs/local-agents.md
- Migration and source admission: docs/source-admission.md
- Deployment: docs/deployment.md
- Recovery and rollback: docs/recovery-and-rollback.md
