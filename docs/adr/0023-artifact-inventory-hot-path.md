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
6. Preserve full receipt and binary SHA-256 verification on the secure evidence path. Do not add a digest cache or weaken the default integrity path.
7. Use `verify_integrity=False` only for the routine MCP developer-component list. Receipt schema, binary type, size, executable metadata and installation layout remain checked; skip only the full binary hash and return `integrity_verified=false`. Operator CLI inventory and Codebase Memory evidence retain full hashing.

## Consequences

- Routine status/inventory imports avoid installer-only module loading.
- Cached manifest validation is performed once per cache miss, not once per caller.
- Codebase Memory avoids duplicate receipt I/O and JSON parsing.
- The routine MCP component list avoids repeated full binary hashing and explicitly exposes the reduced assurance level; the CLI and Codebase Memory secure path remain fully verified.
- No third-party dependency, daemon, network hop or public MCP tool is added.
- Same-host benchmarks are required before quantifying performance improvement.
