# One-command runtime migration

The migration is run on the mini-PC because the canonical source tree is local to that host.

## Command

~~~bash
git clone --branch feat/lean-runtime-migration https://github.com/Joka-kun/mcp-lab.git ~/mcp-lab && cd ~/mcp-lab

# Read-only preflight
./bin/mcp-lab migrate-home-lab

# Apply only after the preflight passes
./bin/mcp-lab migrate-home-lab --apply --install --publish
~~~

The private repository requires GitHub authentication. Use an SSH clone URL instead if the mini-PC already has an authorized GitHub SSH key.

## Prerequisites

- Gitleaks **8.30.1** available on PATH; the migration refuses other versions.
- Python 3.12 or uv for the isolated runtime environment.
- Git configured with user.name and user.email.
- Authenticated Git access for both clone and push.
- The reviewed Home Lab source tree mounted at /olympus/hermes-data/projects/Home_Lab/source.

## Read-only preflight (recommended)

After cloning and changing into `~/mcp-lab`, run:

~~~bash
./bin/mcp-lab migrate-home-lab
~~~

This performs the source selector parity check, exact module selection, Python/uv toolchain check, Python syntax compilation and Gitleaks scan in a temporary directory. It does not copy runtime files, create .venv, write config, start services or create Git commits. Proceed to the apply command only after this preflight passes.

The command does not install Gitleaks or tunnel-client, start services, or change system configuration. `--publish` requires `--install` so publication cannot precede the MCP handshake. If the handshake fails, the source and production remain untouched and no commit or push is made. Newly created runtime files are rolled back; the isolated venv is retained for troubleshooting. Pre-existing identical runtime files are never deleted.

If migration completes its local commit but pushing fails, fix Git authentication and rerun the command from the existing ~/mcp-lab clone:

~~~bash
./bin/mcp-lab migrate-home-lab --apply --install --publish
~~~

Do not clone again: the publisher recognizes the already-imported files and retries pushing the existing commit without creating a duplicate.

## What the command does

1. Checks the exact source selector, server and requirements-lock SHA-256 values.
2. Runs the selector's read-only --check against the deployed runtime.
3. Selects 50 runtime modules after the explicit exclusion plus six candidate-only modules.
4. Resolves the one declared basename collision in favor of the runtime copy.
5. Copies only 56 Python files, the requirements lock and a generated per-file SHA-256 manifest.
6. Compiles every Python file without executing the server.
7. Runs Gitleaks on the staged snapshot.
8. Creates .venv and synchronizes the pinned runtime dependencies.
9. After installation and copy, launches the imported server through the pinned MCP SDK and performs initialize/tools/list without calling tools; accepts only the 41- or 42-tool runtime contract.
10. Writes runtime/TOOL-CATALOGUE.json with the exact server identity, tool names, descriptions and input schemas; scans this generated snapshot with Gitleaks.
11. Only after protocol and secret acceptance, stages the runtime files, source manifest and tool-catalogue snapshot, scans the staged diff, commits and pushes this branch.

## What it does not do

- It does not move or delete the original source.
- It does not copy project indexes, registries, databases, workflow/task-tracking state or caches.
- It does not copy API keys, tunnel profiles, environment files, logs or backups.
- It does not install or start a systemd service.
- It does not stop or replace the existing MCP server or tunnel-client.
- It does not change router, firewall or network configuration.

## After migration

Review runtime/SOURCE-MANIFEST.json and runtime/TOOL-CATALOGUE.json, then run:

~~~bash
./bin/mcp-lab status
./bin/mcp-lab config validate
./bin/mcp-lab tunnel doctor
~~~

Run the read-only protocol check before configuring the tunnel:

~~~bash
./bin/mcp-lab verify --expected-count 41
~~~

Use expected-count 42 when the optional artifact tool is enrolled. The verifier performs MCP initialize and tools/list only; it calls no tools and needs no Tunnel ID or Runtime API Key. Then run config/tunnel commands after mcp-lab setup. Do not start a new tunnel-client process until the old process using the same Tunnel ID is stopped.

Project identities and indexes are rebuilt after the move. This is intentional and was approved by the owner.
