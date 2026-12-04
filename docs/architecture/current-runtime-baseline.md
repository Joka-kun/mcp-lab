# Current runtime baseline

**Snapshot date:** 2026-12-04  
**Purpose:** record primary-source evidence and operational limits before consolidating the runtime.

## Verified source and deployment identity

- The source server module and the deployed server module were read independently.
- Their SHA-256 values match: bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286.
- The deployment manifest records installed system service artifacts and ownership/mode metadata.
- A matching server-file hash proves that file is byte-identical; it does not prove every runtime dependency, service state or configuration is current.

## Runtime shape

- Production runtime baseline: Python 3.12 and MCP Python SDK v1.30.0.
- The runtime has 38 registrar entries.
- The accepted smoke contract expects 42 tools when the required artifact environment is present; 41 can be exposed when that environment is absent.
- The same server implementation is used by a stdio tunnel binding and a separate loopback-only Streamable HTTP gateway.
- The HTTP gateway binds to 127.0.0.1:8808, requires a bearer token and uses the SDK's Streamable HTTP application.
- Historical evidence dated 2026-12-01 records the 42-tool HTTP self-check and active/enabled service checks. A fresh systemd status was not available in this review; current live service state is therefore not marked PASS.

## Existing runtime engineering observations

- The server registration layer accesses private SDK internals, including tool-manager and MCP-server internals. This is a major-version upgrade risk; prefer public SDK APIs when consolidating.
- The HTTP wrapper buffers an unbounded POST body. Add a streaming body limit before reuse.
- The HTTP wrapper compares SHA-256 digests with ordinary equality while describing the comparison as constant-time. Replace with hmac.compare_digest.
- The JSON-RPC batch rejection path assumes each frame is a mapping after filtering. Add malformed/mixed-batch negative tests.
- The tool registry is configuration-dependent. The exact runtime environment and live tools/list response are the authority, not a copied static count.

## MCP Lab prototype status

The current PR #1 prototype has a custom stdio MCP server/client and a static backend route registry. It currently has:

- one example public tool route rather than the existing 42-tool catalogue;
- stdio transport only in the executable CLI;
- configuration fields for Streamable HTTP that are not backed by a working HTTP adapter;
- a tunnel ID and Runtime API Key reference that are parsed but not used to configure tunnel-client;
- a hand-written JSON Schema subset;
- no real tunnel-client integration test or full production-runtime parity test.

The prototype has 75 passing unit tests on CI #47, but this is not evidence of live tunnel compatibility or production readiness.

## Source-admission boundary

The candidate source root remains review-required. Its Git status includes modified documentation and untracked files; the marker audit is not exhaustive. No production runtime files were copied or modified as part of this review.

Before source consolidation, record the exact canonical root, HEAD, dirty/staged/untracked state, file paths, modes, sizes, SHA-256 values, licenses, dependencies and test commands. Import only reviewed paths. Keep the original source tree unchanged until the unified candidate passes acceptance.

## Version boundary

- Production MCP SDK: 1.30.0.
- MCP SDK 2.3.0: isolated candidate only.
- Installed tunnel-client: 0.0.20+c2144b0904980bcbae2636cdca4f4167e9818e0b.
- Tunnel-client 0.0.22: latest stable candidate, not yet qualified for the active profile.
- No production SDK, tunnel-client, profile, service, port or router change was made during this review.

## Architecture conclusion

The existing runtime already provides the core MCP server behavior and both required transports. The minimum target is to consolidate the canonical server and its tools into the unified repository, use the official tunnel-client directly, and expose the same server to local agents.

A second custom gateway is not required unless stable public tool contracts across incompatible backend replacements or simultaneous multi-server aggregation becomes a confirmed requirement.
