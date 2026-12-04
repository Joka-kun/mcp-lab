> **Maintainer-only procedure:** source admission is used by maintainers to import a selected existing MCP runtime into the repository. It is not part of normal installation for friends or other operators.

# Runtime source admission and migration policy

## Scope

MCP Lab imports only the exact runtime inputs selected by the current deployment script. It does not migrate the surrounding project workspace or operational state.

The canonical source root on the test server is:

operator-selected source directory (mounted read-only as /source)

The active selector is deployment/deploy_runtime_20261130.sh (SHA-256 b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910). This is the re-reviewed checkpoint. The full current selector was read, and its selection rules, 56 selected names, deployment directory and manifest inventory were independently compared. The original checkpoint was 2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c; its exact historical bytes were not recovered. The selector is treated only as data; no legacy deployment code is executed. Full source/deployed byte comparison still must pass at execution time. Its legacy --check depends on host-specific paths and is not executed inside MCP Lab. Instead, the offline migrator verifies exact file inventory, byte hashes, deployment manifest and recorded versions against both explicit read-only roots.

## Exact selection

- runtime/: 51 top-level Python files.
- Excluded: one temporary module explicitly excluded by the source selector.
- Included runtime modules: 50.
- Active candidate list: seven names from the deployment selector.
- one duplicate candidate module exists in both source roots with different bytes. The selector pins the two SHA-256 prefixes and explicitly chooses the runtime copy.
- Six candidate-only modules are added.
- Expected imported Python file count: 56.

The migration script refuses to proceed if the selector, server or dependency lock hash changes, if the source/deployment parity check fails, if a selected file is missing, if an unexpected collision appears, or if the selected file count changes.

## Pinned source identities

| Input | SHA-256 |
|---|---|
| Deployment selector | b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910 |
| runtime/server.py | bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286 |
| Runtime requirements lock | 5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11 |
| Runtime side of scoped-router collision | 1cf70937d65e |
| Candidate side of scoped-router collision | 58eee02245e6 |

## Migration behavior

The maintainer-only staged migration:

1. verifies the exact selector, server and lock hashes;
2. directly compares selected source bytes against deployed files and their deployment manifest; never executes the host deployment script;
3. selects the exact 56 Python modules;
4. compiles every Python file and scans the temporary snapshot with Gitleaks;
5. only in explicit --stage mode writes the exact selected files, lock and SOURCE-MANIFEST.json into a new inactive .migration/candidate-* directory;
6. checks the manifest and all bytes before and inside a separate candidate image;
7. installs hash-pinned dependencies only in the candidate image;
8. compares offline MCP discovery with an independent reference catalogue.

No host virtual environment, Git publication or active runtime promotion is performed by these commands.

The original source tree is never modified. The script does not use git add . or git add -A.

## Deliberate exclusions

The migration does not copy:

- .git, .venv, __pycache__, build output or caches;
- project indexes, project registries, project identities or workflow/task-tracking state;
- databases, logs, backups, customer/user data or model weights;
- .env, API keys, private keys, certificates or tunnel profiles;
- systemd units, sudoers files, root helpers, firewall rules or router configuration;
- historical installers, deployment output or generated deployment_sha256.json.

Project identities and indexes will be registered/rebuilt after the runtime move, as explicitly approved by the owner.

## Admission status

**Candidate snapshot — pending execution.**

The selector, server.py, dependency lock and collision rule have been read and pinned. The migration script adds the remaining checks at execution time. No source files have been copied yet, no Gitleaks result has been claimed, and no production service has been changed.

A successful copy is not by itself production acceptance. The imported server must still pass dependency/import checks, MCP initialize, tools/list, exact 41/42-tool surface checks, read-only tool calls and local-agent interoperability.
