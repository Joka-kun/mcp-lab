# One-command runtime migration

## Status: blocked pending Docker-first implementation

The owner requires the complete MCP Lab application to run inside Docker from the selected project folder. The current migration implementation still creates a host .venv, invokes host Python/Gitleaks and assumes host-side paths. It does not satisfy that requirement.

**Do not run the current migration apply/install/publish command.** The command has not been run, and the original Home Lab source and production services remain untouched.

## Target command surface

After the container migration runner is implemented, the mini-PC workflow will be:

~~~bash
git clone --branch feat/lean-runtime-migration https://github.com/Joka-kun/mcp-lab.git /path/to/project
cd /path/to/project

# Read-only preflight inside the pinned migration container
./bin/mcp-lab migrate-home-lab --check

# Apply only after the preflight and container build pass
./bin/mcp-lab migrate-home-lab --apply --publish
~~~

The checkout may be placed in any user-selected project directory. The command must not depend on /root, the caller's HOME, a host Python installation or a globally installed tunnel-client.

## Required migration design

1. The host launcher resolves the checkout root and invokes a project-scoped Compose migration job.
2. The canonical source root is mounted read-only at a fixed container path such as /source; the repository checkout is the only writable source destination.
3. The selector's read-only parity check, pinned source hashes, module selection, collision rule, syntax compilation and Gitleaks scan run inside the migration container.
4. The migration copies only the 56 approved Python modules, dependency lock and generated source manifest. It never moves or deletes the original source.
5. The project image is built with the exact imported dependency lock and pinned MCP SDK.
6. MCP initialize/tools/list acceptance runs in a container with zero tool calls and accepts only the 41-tool default or 42-tool configured profile.
7. The exact tool catalogue and input schemas are recorded, bound to the source manifest by SHA-256 and scanned with Gitleaks.
8. Publication occurs only after all gates pass. Git authentication must be supplied without copying private keys or tokens into the image or repository.

The migration orchestrator must not mount the Docker socket into an application container. The host-side launcher may sequence Compose build/run operations; application logic and runtime checks remain containerized.

## Deliberate exclusions

The migration does not copy:
- .git, host virtual environments, caches or build output;
- project indexes, project registries, project identities or workflow/task-tracking state;
- databases, logs, backups, user data or model weights;
- .env, API keys, private keys, certificates or tunnel profiles;
- systemd units, sudoers files, root helpers, firewall rules or router configuration;
- generated deployment output or unrelated host files.

All MCP Lab config, mutable data and logs are stored under the selected project directory. The original source tree remains available for rollback.

## Acceptance gates

- Container image builds reproducibly for the supported mini-PC architecture.
- Container processes run as non-root and have no Docker socket or host-home mount.
- Source mount is read-only and project checkout is the only writable migration target.
- Gitleaks 8.30.1 and syntax checks pass on the exact staged snapshot.
- Dependency/import checks pass in the built image.
- MCP initialize/tools/list passes for the exact 41/42-tool profile; no tools are called during protocol acceptance.
- Tool catalogue hash matches the manifest binding.
- Local agent stdio and desktop-to-mini-PC SSH stdio pass.
- Existing tunnel-client and production service remain untouched until a separate cutover is approved.
