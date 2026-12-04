# Current runtime baseline

**Snapshot date:** 2026-12-04  
**Purpose:** record primary-source evidence and operational limits before consolidating the runtime.

## Verified source and deployment identity

- The declared source-of-truth directory is /olympus/hermes-data/projects/Home_Lab/source/runtime, as recorded by /opt/homelab-ai-dev/deployment_sha256.json.
- The active deployment selector is /olympus/hermes-data/projects/Home_Lab/source/deployment/deploy_runtime_20261130.sh.
- /opt/homelab-ai-dev/runtime is a generated deployment, not an editable source tree. The selector stages it from the project source and explicitly prohibits in-place editing.
- Deployment composition includes the source/runtime modules plus seven explicitly selected source/candidates modules, excludes homelab_fcc_temporary.py, and uses a declared basename-collision rule. The complete admission set must follow the selector rather than a bulk directory copy.
- The source server.py and deployed server.py were read independently. Both are 20,317 bytes and have SHA-256 bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286.
- A matching server-file hash proves that file is byte-identical; it does not prove every runtime dependency, selected candidate, service state or configuration is current.
- The older /home/core/homelab-mcp starter package and 2026-11-27 source manifest are historical. They are not the current source authority.

## Runtime shape

- Production runtime baseline: Python 3.12.3, MCP Python SDK 1.30.0 and Pydantic 2.14.3, as recorded in the deployment manifest.
- The runtime has 38 registrar entries.
- The reviewed smoke contract expects 42 tools when the optional artifact configuration is present; 41 can be exposed when it is absent.
- The same server implementation is used by a stdio tunnel binding and a separate loopback-only Streamable HTTP gateway.
- The HTTP gateway binds to 127.0.0.1:8808, requires a bearer token and uses the SDK's Streamable HTTP application.
- Historical evidence dated 2026-12-01 records the 42-tool HTTP self-check and active/enabled service checks. A fresh live systemd status and live tools/list were not obtained in this checkpoint; current live service state and live tool count are therefore not marked PASS.

## Existing runtime engineering observations

- The server registration layer accesses private SDK internals, including tool-manager and MCP-server internals. This is a major-version upgrade risk; prefer public SDK APIs when consolidating.
- The HTTP wrapper buffers an unbounded POST body. Add a streaming body limit before reuse.
- The HTTP wrapper compares SHA-256 digests with ordinary equality while describing the comparison as constant-time. Replace with hmac.compare_digest.
- The JSON-RPC batch rejection path assumes each frame is a mapping after filtering. Add malformed/mixed-batch negative tests.
- The tool registry is configuration-dependent. The exact runtime environment and live tools/list response are the authority, not a copied static count.

## MCP Lab prototype status

The current PR #1 prototype has a custom stdio MCP server/client and a static backend route registry. It currently has:

- one example public tool route rather than the existing conditional 41/42-tool catalogue;
- stdio transport only in the executable CLI;
- configuration fields for Streamable HTTP that are not backed by a working HTTP adapter;
- a tunnel ID and Runtime API Key reference that are parsed but not used to configure tunnel-client;
- a hand-written JSON Schema subset;
- no real tunnel-client integration test or full production-runtime parity test.

The prototype has 75 passing unit tests on CI, but this is not evidence of live tunnel compatibility or production readiness.

## Source-admission boundary

The source path has been identified, but the source root is not accepted for import.

The latest read-only Git audit of the Home Lab project reported:

- branch main, HEAD bc366c6a1501d2a6c10fac16cd4b76325c4778b7;
- tracked modifications to ROADMAP.md and WORK_LOG.md;
- five untracked paths;
- 30 directories and 358 entries scanned;
- no nested Git repositories or symlinks in the scanned scope;
- full_marker_audit=false, exhaustive=false, and canonical_root_status=CANDIDATE_ROOT_REVIEW_REQUIRED.

The old source/SOURCE_MANIFEST.json is a 2026-11-27 capture of the previous /home/core/homelab-mcp source root. The current source/README.md explicitly classifies it as historical, not as current source or dependency authority.

Before source consolidation, record the exact active deployment path set, HEAD, dirty/staged/untracked state, file paths, modes, sizes, SHA-256 values, licenses, dependency closure and test commands. Import only reviewed paths. Keep the original source tree unchanged until the unified candidate passes acceptance.

## Version boundary

- Production MCP SDK: 1.30.0.
- MCP SDK 2.3.0: isolated candidate only.
- Installed tunnel-client: 0.0.20+c2144b0904980bcbae2636cdca4f4167e9818e0b.
- Tunnel-client 0.0.22: stable candidate, not yet qualified for the active profile.
- No production SDK, tunnel-client, profile, service, port or router change was made during this review.

## Architecture conclusion

The existing runtime already provides the core MCP server behavior and both required transports. The minimum target is to consolidate the canonical server and its tools into the unified repository, use the official tunnel-client directly, and expose the same server to local agents.

A second custom gateway is not required unless stable public tool contracts across incompatible backend replacements or simultaneous multi-server aggregation becomes a confirmed requirement.
