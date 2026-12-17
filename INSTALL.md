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

The checkout launcher uses a frozen Cargo build for source commands.
The independent comparison scripts in CI still use Python.

## Combining Worker results

Compose automatically starts an isolated integration service. It watches a
compatible registry for approved results from independent Beads tasks and
builds one proposal per workspace. See [automatic integration](docs/mcp-workflow.md#automatic-project-integration-in-the-rust-preview)
for eligibility, conflict handling and the verification boundary.
