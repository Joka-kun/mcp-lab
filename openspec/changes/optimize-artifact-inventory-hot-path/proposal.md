# Proposal: Optimize component inventory and installation evidence

## Why

Routine component status and inventory operations import modules used only for downloading, archive parsing, temporary staging and cleanup. The same operations also repeat manifest validation even though `components.load_manifest` already validates and caches the source manifest. Codebase Memory then reopens the installation receipt after the artifact installer has already verified that receipt and the binary digest.

These paths add avoidable import work, validation work and filesystem I/O to common status operations.

## What Changes

- Defer HTTP, archive, temporary-directory and cleanup imports until the operation that needs them.
- Make the validated manifest cache the single schema-validation boundary.
- Add an immutable `ComponentInstallEvidence` result for callers that need the verified executable, version and digests.
- Preserve the existing `component_install_status() -> Path | None` API.
- Make Codebase Memory reuse the validated evidence instead of reopening the receipt.
- Use reduced-assurance inventory for the read-only CLI/MCP status summary and MCP developer-component listing; disclose `component_integrity_status=not_checked` in the summary and `integrity_verified=false` on component rows. Retain full hashing for operator `components list` and Codebase Memory evidence.
- Inspect existing component-state directory chains with one no-follow `lstat` per reached path segment, preserving distinct missing, symlink, non-directory and inspection-error behavior.
- Consolidate download, bounded extraction and SHA-256 streaming on one shared 1 MiB I/O chunk constant.

## Capabilities

### Modified Capabilities

- developer-ecosystem: define the low-overhead component inventory and shared verified installation-evidence boundary.

## Impact

- No new runtime dependency, process, service or public MCP tool.
- No change to archive allowlists, redirect policy, receipt schema, executable hashing or installation semantics.
- The full binary SHA-256 remains verified on the existing secure path.
- Performance claims remain unquantified until the same-host benchmark can execute on the current head.
