# MCP Lab engineering guide

## Start with the requested revision

Work from the repository root. Read `ROADMAP.md`, the matching change under
`openspec/changes/`, and the issue or PR acceptance criteria. Check
`git status --short --branch`, the configured remote, default branch and
exact PR head. Preserve unrelated work. If the checkout has local edits,
use an isolated checkout based on the verified head. Reuse the implementation
branch and PR. Never force-push over a moved head.

Record the base SHA, intended checks and affected surfaces before significant
work. Update the existing OpenSpec change or create one for substantial new
contracts. Validate it with the pinned standalone OpenSpec binary before
implementation. Avoid running OpenSpec init or update as background setup.
Keep private specifications outside Git. Archive only with confirmation.

## Current runtime and limits

MCP Lab is standalone. Never depend on a Home Lab registry, service or host
management plane. Docker is the installation path. The host needs Git, a local
Linux Docker Engine and Compose v2. The application is the Rust crate under
`experiments/core-rs`. Its historical directory and binary name are still used
by packaging. Do not reintroduce a Python package, uv bootstrap or host venv.
The independent parity matrix and native Beads tests run in Rust.

Read these files first for the relevant surface.

| Surface | Entry points |
| --- | --- |
| Installation and image | `mcp-lab`, `scripts/install-docker.sh`, `Dockerfile`, `compose.yaml` |
| MCP catalog, profiles and transports | `src/main.rs`, `src/local_transport.rs`, `tests/transport_e2e.rs` |
| Live reads and state validation | `src/observer.rs`, `src/registry_cli.rs`, `src/inventory.rs` |
| Commands and upstream components | `src/cli.rs`, `src/artifacts.rs`, `versions/components.lock.json` |
| Tasks, sessions and execution | `src/dev_tasks/`, `src/dev_workflow.rs`, `src/workflow_runs.rs` |
| Broker and Docker qualification | `src/broker.rs`, `examples/broker_probe.rs`, `scripts/ci/docker_e2e.sh` |

Rust source, example and test paths above are relative to the crate.
All other paths are relative to the checkout.

Compose defaults to the live read-only profile. The canonical tool catalog is
`DESCRIPTORS` in `src/main.rs`. Check dispatch, `Observer::live_writable` and the
profile tests for authorization. The installer creates an empty schema-12
registry via `src/registry_init.rs`. Writable access requires explicit opt-in. A catalog descriptor, fixture response or successful container
start cannot establish production parity. Keep the migration gate open
until real workflows, recovery and permissions have been verified.

## Engineering workflow

- Git owns source history. GitHub owns PRs and CI. Beads owns engineering
  tasks and dependency edges. SQLite holds execution history. OpenSpec owns
  requirements and design. Keep the roadmap short and current after each session.
- Use the user's selected access path. For direct Git work, keep patches local
  until publication is authorized. For a connected MCP Lab workflow, select the
  full registered workspace ID, inspect context and unfinished work, open a
  private session and reuse the matching Bead. Respect leases, save handoffs
  and release on a planned stop. Never bypass a denied operation.
- On the managed path use approved test profiles and submit a unified diff
  through Broker. Review the verified tree and show the publication preview.
  Require confirmation, then use exactly one publication path. Verify the base
  and tree before recording publication. Close Beads only through verified
  completion with the run ID, base commit and verified tree.
- Use Codebase Memory only with a fresh exact-HEAD receipt and coverage for
  the paths in question. Never index a dirty checkout. Use direct authorized
  reads when coverage is missing. Load applicable Superpowers skills when
  available and report only skills actually loaded.
- Reuse the existing workspace store or the private Beads store provisioned
  by the adapter. Never create a checkout-local store to work around access
  limits. Keep the shared maintenance barrier ahead of the workspace lock.
  Exclusive initialization must finish validation before the readiness receipt.
  Backup and restore hold the maintenance barrier exclusively.

## Safety and dependencies

Keep operator data, credentials, test stores and logs outside the source tree.
Use private disposable roots for fixtures. Never point fixture variables at
live state or relax a fixture guard to make a deployment pass. Keep one writer
per state domain. Require registered workspace identity, bounded reads,
canonical paths and protection against traversal, symlinks and races.

Keep one executable MCP catalog. Enforce authorization at dispatch and test
denials for every affected profile. Reuse native process supervision in
`src/native_process.rs`. Use fixed executables and structured arguments,
explicit environments, timeouts and output limits. Never pass model-provided
shell strings to a host. Only Broker may mount the Docker socket. Keep Core
unprivileged, network-isolated and free of host-management credentials.

Use Cargo.lock and the component manifest for reproducible builds. Verify
upstream release identity, archive size and SHA-256 on both Linux architectures.
Update binary pins and receipts together. Keep prior versions available for
recovery. Record candidate, installed, qualified and activated states separately.
Require fresh native evidence for a new version. Superpowers stays agent-side.

## Shared project updates

Let the Compose integration service collect approved Worker runs for one
workspace. Inspect the proposal and source Beads as described in
[the operator workflow](mcp-workflow.md#automatic-project-integration-in-the-rust-preview).
Never carry individual approvals over to the combined tree. Resolve conflicts
as new work. Keep the contributing tasks and evidence intact.

## Verification from the repository root

Use Rust 1.99.1 with rustfmt and Clippy. The checkout launcher uses a frozen
build. Fetch locked dependencies first for local development.

```sh
manifest=experiments/core-rs/Cargo.toml
cargo +1.99.1 fetch --locked --manifest-path "$manifest"
cargo +1.99.1 fmt --manifest-path "$manifest" --all -- --check
cargo +1.99.1 clippy --manifest-path "$manifest" --locked --all-targets -- -D warnings
cargo +1.99.1 test --manifest-path "$manifest" --locked
docker compose config --quiet
bash scripts/ci/docker_e2e.sh
```

Check `.github/workflows/ci.yml` and `scripts/ci/run-checks.sh` for the shared
suite and receipt. Run native component tests in disposable workspaces.
For install changes use a clean clone and fresh external state, run
`./mcp-lab install`, inspect both services, exercise MCP stdio and tear down
only that test project. The Docker probe must observe a real worker exit,
its output and the matching audit operations. Report ignored or skipped tests.

## Publication and rollout

Run local checks by default and use GitHub checks for publication. Record local
verification, GitHub checks and production separately. Confirm publication after preview.
Require passing checks and secret scanning on the exact PR head and merged
default branch for a release. Tag versions must match Cargo and CHANGELOG.md.
Never infer a merge or rollout from a successful build.

Production requires separate operator confirmation. Use the registered
deployment configuration, selected overrides and revision-bound update from
a separate operator process. Preserve the rollback image and backup receipt.
Verify the running SHA, image ID, Core readiness, Broker health and exposed
catalog. Record sensitive details in the private operator log and reference
its receipt in the roadmap. Never restart a live stack as part of development.
