# Installing the Rust preview

## Scope

The [quick start](QUICKSTART.md) targets Linux amd64 with the local Docker
socket at `/var/run/docker.sock`. ARM64 archive checksums have been checked.
Native ARM64 deployment, remote engines and rootless installation still need
qualification. Use a clean checkout and a local filesystem.

## Fresh installation

Run `./mcp-lab install` from the checkout. The installer builds one image for
Core, Broker and on-demand Workers. Rust, Beads, OpenSpec, Codebase Memory
and the Docker CLI are built or downloaded inside Docker. Superpowers stays
in the agent harness. Only Broker receives the Docker socket.

The installer creates a separate project and a private directory under
`${XDG_STATE_HOME:-$HOME/.local/state}/mcp-lab`. A short-lived container assigns
the new directories to UID 65532. The installer writes the project name,
image, source revision, socket group and state path to a private `.env`.
It refuses to overwrite an existing deployment. If Compose fails after
configuration, inspect `docker compose logs` before retrying with
`docker compose up --wait --no-build`.

## Operation

- Check services with `docker compose ps`.
- Check the binary with `docker compose exec -T mcp mcp-lab --version`.
- Connect via `docker compose exec -T mcp mcp-lab server run --live-read-only`.
- Stop the project with `docker compose down`. External state survives.

Rust creates a private schema-12 SQLite registry for a fresh installation.
The observer reads that registry without changing it. The preview does not
migrate live data or provide the full write workflow. Keep production and
its recovery images separate until migration and rollback are qualified.

## Source checks

For development outside Docker, install Rust 1.99.1 and run the following
from the repository root.

```sh
cargo +1.99.1 fetch --locked --manifest-path experiments/core-rs/Cargo.toml
cargo +1.99.1 test --locked --manifest-path experiments/core-rs/Cargo.toml
bash scripts/ci/docker_e2e.sh
```

On first use the checkout launcher builds from the lockfile without network
access and honors Cargo's target directory (including `CARGO_TARGET_DIR`).
It caches the tested binary in a checkout-specific directory and reuses it on
later launches. To build a fresh copy, set `MCP_LAB_BIN` to a new local directory
that supports hard links. The launcher does not replace an unusable cache entry.
The shared CI checks run without Python.

## Combining Worker results

Compose automatically starts an isolated integration service. It watches a
compatible registry for approved results from independent Beads tasks and
builds one proposal per workspace. See [automatic integration](docs/mcp-workflow.md#automatic-project-integration-in-the-rust-preview)
for eligibility, conflict handling and the verification boundary.

## Workspace observer

Use the existing Compose projects mount for four additional read-only tools.

~~~sh
docker compose exec -T mcp mcp-lab server run --live-workspace-read-only
~~~

The original inventory remains registry-wide. The following calls accept only
a registered lowercase UUID in `workspace_id`. The workspace must exist
below `MCP_LAB_PROJECTS_ROOT` without crossing symlinks. Core must own the
projects root, which must be separate from the registry and must disallow
group and other writes. The operator selects this root at startup.

- `workspace_metadata_status` checks Beads and OpenSpec access without provisioning either store.
- `workspace_migration_status` reads the existing receipt or reports a missing migration.
- `workspace_unregister_preview` counts project references and active workflows. It cannot remove a registration.
- `openspec_read_artifact` reads a bounded allowlisted proposal, design, tasks or spec delta from the registered local or private OpenSpec store; it does not provision or write files.

Both observer modes expose `dev_test_profiles`. It reads only the operator's
approved profile policy from the environment, without opening the registry.
Omit `workspace_id` (or use null) for the global default; a matching override
key selects its workspace default. Unknown keys use the global default.
The response contains only profile IDs and default flags, never images or commands.
Missing or invalid policy fails closed.

All live observer modes expose `infrastructure_targets`: read typed grants from the existing registry under its maintenance barrier. Pass `include_disabled: true` to include disabled targets; credential references are never returned. Omission or null uses the default (false); more than 1000 matching rows fails without a partial result.

For inventory and profile discovery alone, keep `--live-read-only`. Neither mode enables writes.

An explicitly trusted operator may select `--live-full-read-only` instead. It retains the base observation tools and adds only `host_targets` via the configured Host Gateway (Full role, no mutations). The explicit `--live-writable` mode adds only `workspace_rename` to the Full observer. It updates the existing private schema-12 SQLite registry and a matching project label in one transaction. Other write tools remain unavailable; no live mode dispatches through disposable fixtures. Existing journal files, maintenance contention and pending restore cause refusal. This preview is not a production migration path.


### Superpowers (проверенные инструкции)

В live MCP доступны `developer_skills_list` и `developer_skill_read`. Оригинальные навыки v7.1.0 проверяются по закреплённым Git blob SHA-1; возвращается только текст, исполнение скриптов не предусмотрено. Docker включает read-only комплект в `/opt/mcp-lab/_vendor/superpowers`. В checkout запустите Core из корня проекта либо задайте операторский абсолютный `MCP_LAB_SKILLS_ROOT`, содержащий `_vendor/superpowers/skills`. Полноценный agent-side plugin устанавливается отдельно.
