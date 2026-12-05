# Design: Component inventory hot path

## Current cost centers

1. `mcp_lab.artifacts` imports `tarfile`, `tempfile`, `shutil` and `urllib.request` at module import even when a caller only asks for status or inventory.
2. `load_manifest` calls the cached, validating loader and returns a detached copy; artifact callers then call `validate_manifest` again on that already validated copy.
3. Codebase Memory calls `component_install_status`, which verifies the install receipt and binary digest, then opens and parses the same receipt again to recover version and digests.

## Design

- Keep the cached manifest object private and immutable by convention. Public `load_manifest` continues returning a detached copy; its internal cache miss remains the one place that parses and validates a manifest.
- Move installer-only standard-library imports into the download, extraction and installation functions. Ordinary status/inventory imports remain lightweight.
- Make the internal binary verifier return the verified binary and parsed receipt together. A frozen, slotted `ComponentInstallEvidence` exposes only the verified path, version and digests.
- Keep `component_install_status` as a compatibility wrapper returning only the path.
- Have Codebase Memory consume `ComponentInstallEvidence` directly; do not duplicate receipt parsing or weaken full binary digest verification.
- Use one no-follow `lstat` result per existing component-state directory segment to distinguish missing paths, symlinks and non-directories without repeated metadata probes.
- Share one bounded 1 MiB I/O chunk constant across download, extraction and digest streaming.
- Keep the routine CLI/MCP status summary on the non-hashing inventory path and disclose `component_integrity_status=not_checked`; the MCP developer-component rows disclose `integrity_verified=false`. The operator `components list` command and Codebase Memory evidence remain fully verified.

## Security invariants

- Pinned URL host/redirect checks, archive entry bounds and executable allowlists remain unchanged.
- Receipt schema, binary size, executable bit and SHA-256 checks remain unchanged.
- The shared CLI/MCP status summary and MCP developer-component inventory may skip full hashing only when explicitly requested; receipt schema, binary type, size, executable metadata and installation layout remain checked. The summary reports `component_integrity_status=not_checked`, and MCP rows report `integrity_verified=false`. Operator CLI inventory and Codebase Memory evidence retain full hashing.
- No mutable cached manifest object is exposed to callers.
