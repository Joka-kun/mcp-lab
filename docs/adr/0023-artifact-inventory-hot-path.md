# ADR 0023: Keep inventory lightweight and installation evidence verified

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

Component status and inventory are common operator operations. They do not download archives, create staging directories, perform HTTP requests or extract executables. Importing those modules on the status path adds cold-start work unrelated to the requested operation.

The component manifest loader already parses and validates a manifest on cache miss, caches the validated source and returns a detached copy. Revalidating that copy in every artifact operation duplicates work without adding a new trust boundary.

Codebase Memory also needs the installed component version and artifact/binary digests. The artifact layer has already read and validated the installation receipt and hashed the executable, but the Codebase Memory adapter then reopens and parses the same receipt.

## Decision

1. Import HTTP request, archive parsing, temporary-directory and cleanup modules only inside download, extraction and install operations.
2. Treat `components.load_manifest` as the single schema-validation boundary. Do not call `validate_manifest` again on the detached result.
3. Return a frozen, slotted `ComponentInstallEvidence` containing the verified binary path, component version, pinned artifact SHA-256 and verified binary SHA-256.
4. Preserve `component_install_status` as a path-only compatibility API implemented through the evidence function.
5. Make Codebase Memory consume the shared evidence and remove its duplicate receipt read.
6. Preserve full receipt and binary SHA-256 verification by default. A bounded process-local LRU may reuse a digest only for the same canonical path and exact file identity (device, inode, size, mtime, ctime, mode, owner and group), after opening with `O_NOFOLLOW` and checking descriptor/path identity before and after use. The first verification in each process performs a full SHA-256 read. Do not persist digests or reuse them across process restarts.
7. Permit `component_inventory(verify_integrity=False)` only for the shared CLI/MCP `lab_status_snapshot` and the MCP developer-component listing. These are non-authoritative summary paths: they must still validate the installation receipt, binary type/size/executable metadata and installation layout, but may skip the full executable hash. The status snapshot reports `component_integrity_status="not_checked"`; each MCP component row reports `integrity_verified=false`. Operator CLI `components list` and Codebase Memory evidence retain full SHA-256 assurance; only the bounded process-local cache in decision 6 may reuse a digest after exact identity revalidation. Reduced-assurance summary inventory must always report `not_checked`/`integrity_verified=false` and must never inherit a cached full-integrity claim.
8. Traverse existing component-state directory chains with one no-follow `lstat` per path segment, rather than separate symlink, existence and directory checks. Keep missing paths distinct from symlinks, non-directories and inspection errors.
9. Use one shared 1 MiB I/O chunk constant for download, bounded extraction and SHA-256 streaming.
10. Resolve the common `.state/components/` root once per inventory request, then inspect only each component/version suffix. Do not cache filesystem identities across requests.

## Consequences

- Routine status/inventory imports avoid installer-only module loading.
- Cached manifest validation is performed once per cache miss, not once per caller.
- Codebase Memory avoids duplicate receipt I/O and JSON parsing.
- The shared CLI/MCP status snapshot and MCP developer-component tool avoid rehashing every installed executable on routine summary/list calls while explicitly reporting reduced assurance.
- Operator CLI `components list` and Codebase Memory evidence retain full integrity assurance. Repeated native calls in one long-lived process may avoid rereading an unchanged binary; every new process still performs a full hash.
- No third-party dependency, daemon, network hop or public MCP tool is added.
- Existing inventory directory traversal performs one no-follow metadata lookup per path segment, reducing redundant filesystem calls without weakening symlink checks.
- The common `.state/components/` prefix is checked once per inventory call rather than once per executable component; per-component identity is still rechecked on every request.
- Download, extraction and digest streaming share one bounded I/O chunk size.
- Same-host benchmarks are required before quantifying performance improvement.

## Performance verification

Run the benchmark on the same host, Python version and dependency lock at the PR base and head:

```sh
python scripts/benchmarks/benchmark_core.py --iterations 30 --warmups 5 --output /tmp/mcp-lab-benchmark.json
```

Compare the recorded revision, platform and Python version, plus first-process and steady-state median/p95 for artifact/status imports, CLI status, CLI component listing, MCP `lab_status` and MCP `developer_components`. The report records that filesystem caches are not flushed. Do not claim a percentage improvement until both revisions have been measured under the same conditions. The 2026-12-11 helper-level digest-cache measurement in `docs/performance.md` is not a full `component_install_status` or deployment-host benchmark and does not qualify production rollout.
