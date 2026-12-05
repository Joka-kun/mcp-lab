# ADR 0023: Centralized component installation evidence and lazy inventory

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

The artifact installer is used by ordinary MCP status/inventory paths and by explicit install operations. Importing archive extraction, download and temporary-directory modules during a read-only inventory request adds unnecessary startup work. The Codebase Memory adapter also used to call the verified component-status API and then reopen the same installation receipt to recover version and digest fields already validated by that API.

The MCP developer-component inventory is a frequently called read path. Rehashing large native executables on every inventory request is unnecessary when the response explicitly distinguishes installation presence from verified binary integrity. Operator-facing CLI inventory should retain full verification by default.

## Decision

1. Keep archive, download, URL parsing and temporary-directory imports inside the functions that need them; importing `mcp_lab.artifacts` for status/inventory must not load those modules.
2. Validate the component manifest once per cached resolved manifest path. Return detached copies from `load_manifest` so callers cannot mutate the shared cache.
3. Expose `ComponentInstallEvidence` through `component_install_evidence`, containing the verified binary path, pinned component version, pinned artifact SHA-256 and receipt-verified binary SHA-256.
4. Keep `component_install_status` as a compatibility wrapper returning only the executable path. Codebase Memory consumes the typed evidence directly instead of reopening the receipt or repeating manifest/architecture lookup.
5. Allow `component_inventory(verify_integrity=False)` for the MCP developer-component listing. It still validates the receipt, binary metadata and installation layout, but skips the potentially expensive executable hash and returns `integrity_verified=false`. The operator CLI uses the default `verify_integrity=True`.
6. Do not cache a successful binary-integrity result across requests. Full verification must detect post-install binary tampering.

## Consequences

- Read-only module imports avoid installer-only standard-library modules.
- The Codebase Memory adapter has one source of truth for the verified component identity and does not parse the receipt twice.
- MCP inventory avoids hashing every installed executable on every tool call while making the reduced assurance explicit in its response.
- CLI inventory and install qualification retain full integrity checks.
- No new runtime dependency, daemon, process, network request or background cache is introduced.
