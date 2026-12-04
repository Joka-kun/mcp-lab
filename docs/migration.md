# Runtime migration

## Status: read-only preflight implemented; apply remains blocked

The old host-oriented apply/install/publish path has been removed. The current migration tool is deliberately limited to read-only qualification inside the pinned Docker image. It does not create a virtual environment, copy runtime files, install dependencies, write manifests or publish Git commits.

Run the image build and preflight explicitly:

~~~sh
./bin/mcp-lab install
./bin/mcp-lab migrate-home-lab --check --source-root /absolute/path/to/Home_Lab/source
~~~

The source path must be absolute and exist. The host launcher resolves the physical path, then Compose mounts it at `/source` read-only. The migrator service has a read-only root filesystem, no project writable mounts, no secret mount and only a temporary `/tmp` tmpfs.

## What the current check verifies

1. The source selector and deployed source parity.
2. Pinned selector and source hashes.
3. The selected runtime/candidate module set and exclusion rules.
4. Python 3.12 toolchain availability inside the image.
5. Python syntax compilation in a temporary directory.
6. Gitleaks scanning in the temporary directory.

A successful check means only that the selected source snapshot is internally consistent and passes these preflight checks. It does not mean the runtime has been imported or that the MCP protocol is accepted.

## Blocked operations

- `--apply`, `--install` and `--publish` are rejected.
- No host or project `.venv` is created.
- No project runtime files, source files, indexes, manifests or tool catalogues are written.
- No Git push is performed by a container.
- No tunnel profile, service, production process, router or firewall is changed.

## Required two-phase pipeline

The next implementation is tracked separately in Beads as `hl7565c2b-eew`.

### Phase A — copy-only staging

- Run only after the read-only preflight passes.
- Use a dedicated stager Compose job; do not make the preflight container writable.
- Mount the admitted source read-only.
- Mount only the project-local `runtime/` destination writable.
- Copy the selector-approved runtime files and pinned dependency lock byte-for-byte.
- Generate `SOURCE-MANIFEST.json` from the exact copied bytes.
- Preserve pre-existing project files and record the precise set created by this staging attempt.

### Phase B — image build and acceptance

- Rebuild the pinned image; install dependencies only during the Docker image build from `runtime/requirements.lock`.
- Run syntax, dependency and Gitleaks checks in the image.
- Run read-only MCP initialize and tools/list with the exact source environment.
- Require the observed tool surface to match the accepted 41/42 profile; do not infer tool count from registrar count.
- Validate unique tool names and object input schemas.
- Generate deterministic `TOOL-CATALOGUE.json` and bind it to `SOURCE-MANIFEST.json` by SHA-256.
- Publish through a separate explicit GitHub commit/PR action after acceptance. The migrator container must not push Git.

If acceptance fails, roll back only files created by Phase A. Do not remove pre-existing files, source files, production state or any other project. Runtime cutover is a separate approved operation with an explicit rollback plan.

## Exclusions

The migration must not import project indexes, project registries, databases, workflow/task-tracking state, secrets, environment files, tunnel profiles, logs, caches, backups, generated deployment manifests or systemd state.

The canonical Home Lab source remains read-only throughout source admission. No production service or router change is part of migration.
