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
7. Permit `component_inventory(verify_integrity=False)` only for routine CLI/MCP status summaries and the MCP developer-component listing. These read-only paths must still validate the installation receipt, binary type/size/executable metadata and installation layout, but may skip the full executable hash; status summaries must report `component_integrity_status=not_checked`, and component rows must set `integrity_verified=false`. Operator `components list` and Codebase Memory evidence retain full SHA-256 verification. Never cache a successful integrity result across requests.

## Consequences

- Routine status/inventory imports avoid installer-only module loading.
- Cached manifest validation is performed once per cache miss, not once per caller.
- Codebase Memory avoids duplicate receipt I/O and JSON parsing.
- The MCP developer-component tool avoids rehashing every installed executable on every routine inventory call while explicitly reporting reduced assurance.
- The CLI status and MCP `lab_status` summaries explicitly report `component_integrity_status=not_checked`; MCP developer-component rows explicitly report `integrity_verified=false`.
- Operator CLI inventory and Codebase Memory evidence retain full integrity checks.
- No third-party dependency, daemon, network hop or public MCP tool is added.
- Same-host benchmarks are required before quantifying performance improvement.
