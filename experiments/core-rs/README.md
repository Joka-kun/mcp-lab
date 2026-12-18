# Rust Core

The production executable is `mcp-lab`, built from this crate. The pinned
Unicode 15.0 projection is stored in `project_unicode15.txt`.

Run the Rust checks from this directory.

```sh
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
```

The Rust live qualification harness produces raw results with
`cargo run --locked --bin parity-harness` after building the core binary. The Rust classifier accepts
`PARITY_RAW` and writes `PARITY_MATRIX`:

```sh
cargo run --locked --bin parity-classify
```

The independent Rust fixture matrix is in `tests/qualification/matrix.rs`.
The historical Python-oracle benchmarks and differential scripts were retired
with the Python runtime.

## Operator tools

Build the tools from the repository root before using the commands in the
operator documentation:

```sh
cargo build --locked --manifest-path experiments/core-rs/Cargo.toml --bins
```

The rootless setup requires both `prepare-rootless-broker` and
`rootless-broker-preflight` in the same directory. Its ACL changes require
explicit `--apply`. A failed qualification leaves a receipt for rollback.
The release tool requires explicit confirmation flags for merge, sync and deploy.
