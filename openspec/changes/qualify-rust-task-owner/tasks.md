## 1. Owner qualification

- [x] 1.1 Exercise real pinned Beads first creation, retry, update, dependency, context and run-less closure through stdio.
- [x] 1.2 Verify access, path, session, lock and receipt boundaries, including process contention and stale writes.
- [x] 1.3 Rehearse native backup and a verified whole-generation restore with rollback retained.
- [x] 1.4 Run Rust checks, OpenSpec and record remaining release gates.

## Verification

Disposable Linux amd64 namespace on base
`c964b25f117d31c5db6a4bfc107c0288ce450e336117ae17a62594f04b5a1f8f`.
Rust 1.99.1, pinned OpenSpec 2.3.0 strict validation, locked offline release
build, formatting and Clippy with warnings denied. Release unit tests: 116
passed, zero failures, eight opt-in harnesses ignored. The post-exchange
sync fault test restored the original inode.

- `check_native_owner.py`: 8/8, including two stdio processes, competing and
  incomplete stores, retries, status/text CAS, dependencies, native readiness
  after blocker closure, denied run-bound completion, two workspace exports,
  corrupted staging, path binding and replacement of registry, runs, Beads
  and Codebase Memory. Python verified the schema-1 bundles.
- `check_native_beads.py`: 2/2. The real 1.3.4 Linux amd64 archive matched
  the manifest; the binary matched SHA-256
  `9185e9798ba044b288e781f7d57f28a48f558654e94572473e49991826e69930`.
  Network namespaces are created without bringing up loopback. No synthetic
  Beads implementation was used for native qualification.
- `check.py` and `check_access_parity.py`: 11/11. Legacy synthetic
  `check_beads_restore.py` plus `check_release_gate.py`: 11/11.
- Release gate: exit 3, not ready. This does not qualify run-bound handoff,
  leases, Worker/Broker, authenticated network transport, WAL, independent
  writers, private spec or migration receipt recovery, or production.
  No state migration, publication, deployment or cutover.
