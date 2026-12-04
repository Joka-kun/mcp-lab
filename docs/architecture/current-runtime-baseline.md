# Current runtime baseline

Snapshot date: 2026-12-04
Status: source inputs identified; repository import pending.

## Runtime identity

- Python runtime: 3.12.3.
- MCP Python SDK: 1.30.0 (production active).
- Pydantic: 2.14.3.
- OpenAI tunnel-client: 0.0.20+c2144b0904980bcbae2636cdca4f4167e9818e0b (installed baseline).
- tunnel-client 0.0.22 remains a candidate and is not automatically installed.
- The server has 38 ordered domain registration entries.
- The read-only smoke contract expects 41 tools by default and 42 when the optional artifact project configuration is enrolled.
- The stdio server has a transport guard for unsupported discovery methods and is the target ChatGPT/local-agent path.
- The existing source runtime also exposes a legacy loopback Streamable HTTP transport. MCP Lab's default ChatGPT and local-agent binding is stdio; the legacy HTTP transport is not enabled or promoted by this migration.

## Source and deployment identity

- Canonical source root: /olympus/hermes-data/projects/Home_Lab/source.
- Active deployment selector: deployment/deploy_runtime_20261130.sh.
- Selector SHA-256: 2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c.
- runtime/server.py SHA-256: bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286.
- Runtime dependency lock SHA-256: 5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11.
- Source server.py and deployed server.py were independently read and had the same SHA-256.
- The selector includes 50 runtime Python modules after one explicit exclusion and six candidate-only modules. The scoped-router collision is resolved in favor of the runtime copy.

## Known portability constraints

The current runtime is a working tool server, not yet a host-neutral package.

- server.py includes the desktop address and user as constants.
- Some modules use existing state paths and project registry functions.
- Optional artifact tools require a registered project identity and environment configuration.
- The server imports domain modules by top-level module name; the migration therefore preserves the flat runtime directory and module names.
- The migration does not rename tools, change schemas or rewrite absolute paths. Portability work follows after the exact source snapshot is imported and tested.

## Target runtime boundary

The imported server runs from runtime/server.py. Its directory is the Python import root, so the existing top-level module imports remain valid.

The tunnel-client binds directly to the server command. Local agents launch the same server command over stdio. No custom gateway is required.

## Read-only verifier

The repository now provides mcp-lab verify. It uses the repository-local pinned MCP SDK 1.30.0 client to launch the selected server over stdio, initialize a session, call tools/list, check unique tool names and object input schemas, and print a deterministic catalogue SHA-256. It does not call any tools and does not require OpenAI tunnel credentials. Use --expected-count 41 for the default profile or 42 when the optional artifact tool is enrolled. A different replacement server can be checked without a fixed count.

## Acceptance still required

- Successful read-only deployment parity check at migration time.
- Gitleaks pass on the exact staged source snapshot.
- Python syntax and dependency/import checks.
- Independent MCP initialize and tools/list.
- Exact 41-tool default and 42-tool enrolled profile contract.
- Read-only tool-call checks.
- Local agent stdio and SSH stdio tests.
- Production cutover and rollback rehearsal, separately approved.


## Docker-first deployment gate (2026-12-04)

The imported source baseline is not yet a portable container runtime. The current source records a desktop address/user in server.py and some modules use existing host state paths and project registry functions. These assumptions must be audited and moved behind project-local configuration before production deployment.

The Docker-first deployment requirement is now accepted. No runtime files have been imported. The source selector, source/deployment parity check and pinned hashes remain the migration inputs, but the migration must execute inside a project-scoped container with the source mounted read-only. No host .venv, systemd unit, global ~/.config path or host-installed tunnel-client is permitted.
