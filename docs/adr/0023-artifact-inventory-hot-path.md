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
6. Preserve full receipt and binary SHA-256 verification by default. Do not add a digest cache or weaken the operator CLI's default integrity path.
7. Permit `component_inventory(verify_integrity=False)` for the shared read-only status snapshot and MCP developer-component listing fast paths. It must still validate the installation receipt, binary type/size/executable metadata and installation layout, but may skip the full executable hash; the returned row must set `integrity_verified=false`. The shared status snapshot MUST return `component_integrity_status="not_checked"`; operator CLI `components list` and Codebase Memory evidence retain full SHA-256 verification. Never cache a successful integrity result across requests.
8. Traverse existing component-state directory chains with one no-follow `lstat` per path segment, rather than separate symlink, existence and directory checks. Keep missing paths distinct from symlinks, non-directories and inspection errors.
9. Use one shared 1 MiB I/O chunk constant for download, bounded extraction and SHA-256 streaming.

## Consequences

- Routine status/inventory imports avoid installer-only module loading.
- Cached manifest validation is performed once per cache miss, not once per caller.
- Codebase Memory avoids duplicate receipt I/O and JSON parsing.
- The shared CLI/MCP status snapshot and MCP developer-component tool avoid rehashing every installed executable on every routine status/list call while explicitly reporting reduced assurance; the status snapshot returns `component_integrity_status="not_checked"` and component rows return `integrity_verified=false`.
- Operator CLI `components list` and Codebase Memory evidence retain full integrity checks.
- No third-party dependency, daemon, network hop or public MCP tool is added.
- Existing inventory directory traversal performs one no-follow metadata lookup per path segment, reducing redundant filesystem calls without weakening symlink checks.
- Download, extraction and digest streaming share one bounded I/O chunk size.
- Same-host benchmarks are required before quantifying performance improvement.
