# Contributing

MCP Lab is one product with explicit module boundaries. Changes should strengthen the shared architecture rather than introduce hidden coupling.

## Before changing code

1. Read the relevant architecture and module documentation.
2. Check the component manifest and qualification state.
3. Confirm the change does not expose secrets or runtime data.
4. Define observable behavior and tests before implementation.
5. Keep Beads, OpenSpec, Codebase Memory and Superpowers as the native owners of their respective domains; do not create replacement subsystems.
6. Track MCP Lab engineering work in the designated Beads store. Record requirements in OpenSpec and link the Beads task ID to the pull request and verification evidence.

## External issue reports

GitHub Issues is an optional channel for bug reports and feature requests. For accepted reports, search the existing Beads backlog before creating a task and include the source issue URL. Keep internal tasks and execution evidence local; do not mirror the Beads backlog to GitHub. Reference the external issue in the PR and use GitHub's native closing keywords only when the change actually resolves the report. Local contributions do not require a GitHub account.

## Pull requests

- Keep changes focused and reviewable.
- Update contracts and documentation when behavior changes.
- Add or update unit, contract and integration tests.
- Pin dependencies and GitHub Actions to immutable versions.
- Include upstream provenance, license metadata and artifact checksums.
- Explain migration and rollback steps for stateful changes.
- Never combine unrelated production upgrades in one change.
- Never mark an upstream component qualified without native-operation and recovery evidence.

## Local validation

Use the Rust toolchain pinned in [CI](.github/workflows/ci.yml). The
[engineering guide](docs/mcp-lab-engineering.md) explains the test boundaries.

~~~bash
manifest=experiments/core-rs/Cargo.toml
cargo +1.99.1 fmt --manifest-path "$manifest" --all -- --check
cargo +1.99.1 clippy --manifest-path "$manifest" --locked --all-targets -- -D warnings
cargo +1.99.1 test --manifest-path "$manifest" --locked
bash scripts/ci/docker_e2e.sh
git diff --check
~~~

Run the independent qualification tests from `experiments/core-rs` with
`cargo test --locked --test qualification -- --ignored --test-threads=1`.
Set `MCP_LAB_TEST_BD` to the pinned Linux amd64 bd executable. Native tests
require bubblewrap with overlay support and user and network namespaces.
Shared CI records unsupported native runs as skipped. Full qualification
(`--all`) requires them. The 267-case matrix runs independently using
`cargo test --locked --test qualification matrix::parity_matrix -- --ignored --exact`.

Record the exact revision and successful checks before merge. When hosted jobs do not start, use an isolated runner and report the checks it actually executed. Production deployment is a separate, explicitly approved operation.
