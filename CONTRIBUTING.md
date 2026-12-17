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

### Python runtime and packaging

Run these checks when changing the Python runtime or package.

~~~bash
uv sync --locked --no-dev
. .venv/bin/activate
python scripts/validate_components.py
python -m unittest discover -s tests -t . -v
python -m compileall -q src tests scripts
uv pip check
git diff --check
~~~

### Rust Core and Worker

For Rust changes, run the checks for each affected crate from the checkout root on Linux. Use the toolchain pinned in the [Core parity workflow](.github/workflows/core-rs-parity.yml).

~~~bash
(cd experiments/core-rs && cargo fmt --all -- --check && cargo test --locked)
(cd experiments/worker-rs && cargo fmt --all -- --check && cargo test --locked)
git diff --check
~~~

Cargo checks do not replace Python validation for changes that affect both runtimes. For parity and native fixtures, follow the prerequisites in the [Rust Core guide](experiments/core-rs/README.md).

Record the exact revision and successful checks before merge. When hosted jobs do not start, use an isolated runner and report the checks it actually executed. Production deployment is a separate, explicitly approved operation.
