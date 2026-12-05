# Design: Component inventory hot path

## Current cost centers

1. `mcp_lab.artifacts` imports `tarfile`, `tempfile`, `shutil` and `urllib.request` at module import even when a caller only asks for status or inventory.
2. `load_manifest` calls the cached, validating loader and returns a detached copy; artifact callers then call `validate_manifest` again on that already validated copy.
3. Codebase Memory calls `component_install_status`, which verifies the install receipt and binary digest, then opens and parses the same receipt again to recover version and digests.
4. Existing inventory directory traversal separately asks whether each state path is a symlink, exists and is a directory, causing redundant metadata lookups for the same path.
5. The common `.state/components/` prefix is traversed again for every executable component during one inventory request.
6. Installed-binary verification separately probes target/bin/receipt/binary paths and reopens the executable to hash it, increasing filesystem work and leaving a final-component replacement window between checks.

## Design

- Keep the cached manifest object private and immutable by convention. Public `load_manifest` continues returning a detached copy; its internal cache miss remains the one place that parses and validates a manifest.
- Move installer-only standard-library imports into the download, extraction and installation functions. Ordinary status/inventory imports remain lightweight.
- Make the internal binary verifier return the verified binary and parsed receipt together. A frozen, slotted `ComponentInstallEvidence` exposes only the verified path, version and digests.
- Keep `component_install_status` as a compatibility wrapper returning only the path.
- Have Codebase Memory consume `ComponentInstallEvidence` directly; do not duplicate receipt parsing or weaken full binary digest verification.
- Use one no-follow `lstat` result per existing state-directory segment to distinguish missing paths, symlinks and non-directories without repeated path metadata calls.
- Share one bounded 1 MiB I/O chunk constant across download, extraction and digest streaming.
- Resolve the common `.state/components/` root once per inventory request, then inspect each component/version suffix separately. Do not cache filesystem identity across requests.
- Open the target and `bin/` directories with `O_DIRECTORY|O_NOFOLLOW`; open the receipt and executable relative to those descriptors with `O_NOFOLLOW`. Use `fstat` for type/size, read the receipt from its descriptor, and hash the same executable descriptor. Use `O_PATH` for the reduced-assurance metadata-only binary check.

## Security invariants

- Pinned URL host/redirect checks, archive entry bounds and executable allowlists remain unchanged.
- Receipt schema, binary size, executable bit and SHA-256 checks remain unchanged.
- The shared CLI/MCP status summary and MCP developer-component inventory may skip full hashing only when explicitly requested; receipt schema, binary type, size, executable metadata and installation layout remain checked. The summary reports `component_integrity_status="not_checked"`; component rows report `integrity_verified=false`. Operator CLI `components list` and Codebase Memory evidence retain full hashing.
- No mutable cached manifest object is exposed to callers.
- State-directory traversal remains no-follow and rejects symlinks and non-directory path segments.

## Performance verification

The repeatable benchmark records fresh-process artifact/status imports, CLI status and full CLI component inventory, plus MCP `lab_status` and `developer_components` calls. Compare base and head on the same host with identical Python/dependency versions and filesystem-cache policy; retain raw JSON reports outside the repository and make no percentage claim without measurements.
