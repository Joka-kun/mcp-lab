# Current runtime baseline

Snapshot date: 2026-12-04
Status: deployed file integrity verified; source/deployment divergence HOLD; repository import pending.

## Runtime identity

- Python runtime: 3.12.3.
- MCP Python SDK: 1.30.0 (production active).
- Pydantic: 2.14.3.
- OpenAI tunnel-client: 0.0.20+c2144b0904980bcbae2636cdca4f4167e9818e0b (installed baseline).
- tunnel-client 0.0.22 remains a candidate and is not automatically installed.
- The server has 38 ordered domain registration entries.
- The read-only smoke contract expects 41 tools by default and 42 when the optional artifact project configuration is enrolled.
- The stdio server has a transport guard for unsupported discovery methods and is the target ChatGPT/local-agent path.
- The existing source runtime also exposes a legacy loopback Streamable HTTP transport. MCP Lab's default ChatGPT and local-agent binding is stdio; the legacy HTTP transport is not enabled or promoted by this migration.

## Source and deployment identity

- Canonical source root: operator-selected source directory (mounted read-only as /source).
- Active deployment selector: deployment/deploy_runtime_20261130.sh.
- Selector SHA-256: b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910 (re-reviewed 2026-12-04; previous checkpoint 2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c).
- runtime/server.py SHA-256: bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286.
- Runtime dependency lock SHA-256: 5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11.
- Source server.py and deployed server.py were independently read and had the same SHA-256.
- The selector includes 50 runtime Python modules after one explicit exclusion and six candidate-only modules. The scoped-router collision is resolved in favor of the runtime copy.

## Actual deployment integrity evidence (2026-12-04)

- All 56 deployed Python file SHA-256 values were independently read through the Home Lab read-only connector and matched the deployed manifest. The exact deployed Python basename set matches all 56 manifest entries; no extra or missing Python modules. Repeated manifest reads across batches returned the same SHA-256 `6cd383f0ad6b8205ce18d10ff7f6c989c3d55df8c684248e9be1a6797672517e`. This was a non-atomic read-only audit, not a simultaneous filesystem snapshot.
- Manifest version stamps: Python 3.12.3, MCP 1.30.0, Pydantic 2.14.3. No fresh interpreter or MCP discovery was executed.
- Combined with the preceding 55/56 selected-source audit, the sole known divergence is the Compose adapter. Its deployed bytes are consistent with the manifest; the separately re-read desktop source is 434 lines and has SHA-256 `28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df`, versus the deployed 149-line `62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa`. The current desktop source passes read-only Python syntax validation. Syntax alone does not establish behavioral or security parity.
- Keep the strict source/deployed gate. Recover a provenance-reviewed exact deployed baseline in an independent snapshot if available; retain the hardened source adapter as a separate candidate and qualify its four public handlers and negative authorization cases before adoption. Never overwrite either original or change a manifest merely to obtain PASS. Mini-PC canonical source access remains outside approved read roots. Desktop read-only Git audit confirms source-root `main` at `1542f75f802a88d3bfcbe46461569c5d9b55d671`; tracked changes are limited to `ROADMAP.md` and `WORK_LOG.md`, with five untracked entries. The source-file history lists `1542f75`, `a96bcc0`, `bc366c6` and `7c3b510`. No historical blob bytes were fetched or independently hashed; exact deployed-baseline reconstruction remains HOLD. No arbitrary commands, source copy, Gitleaks run, discovery or deployment was performed.

## Known portability constraints

The current runtime is a working tool server, not yet a host-neutral package.

- server.py includes the desktop address and user as constants.
- Some modules use existing state paths and project registry functions.
- Optional artifact tools require a registered project identity and environment configuration.
- The server imports domain modules by top-level module name; the migration therefore preserves the flat runtime directory and module names.
- The migration does not rename tools, change schemas or rewrite absolute paths. Portability work follows after the exact source snapshot is imported and tested.

## Target runtime boundary

The imported server runs from runtime/server.py. Its directory is the Python import root, so the existing top-level module imports remain valid.

The tunnel-client binds directly to the server command. Local agents launch the same server command over stdio. No custom gateway is required.

## Read-only verifier

The repository now provides mcp-lab verify. It uses the repository-local pinned MCP SDK 1.30.0 client to launch the selected server over stdio, initialize a session, call tools/list, check unique tool names and object input schemas, and print a deterministic catalogue SHA-256. It does not call any tools and does not require OpenAI tunnel credentials. Use --expected-count 41 for the default profile or 42 when the optional artifact tool is enrolled. A different replacement server can be checked without a fixed count.

## Acceptance still required

- Successful read-only deployment parity check at migration time.
- Gitleaks pass on the exact staged source snapshot.
- Python syntax and dependency/import checks.
- Independent MCP initialize and tools/list.
- Exact 41-tool default and 42-tool enrolled profile contract.
- Read-only tool-call checks.
- Local agent stdio and SSH stdio tests.
- Production cutover and rollback rehearsal, separately approved.


## Docker-first deployment gate (2026-12-04)

The imported source baseline is not yet a portable container runtime. The current source records a desktop address/user in server.py and some modules use existing host state paths and project registry functions. These assumptions must be audited and moved behind project-local configuration before production deployment.

The Docker-first deployment requirement is now accepted. No runtime files have been imported. The source selector, source/deployment parity check and pinned hashes remain the migration inputs, but the migration must execute inside a project-scoped container with the source mounted read-only. No host .venv, systemd unit, global ~/.config path or host-installed tunnel-client is permitted.


## Preliminary source portability audit (read-only, 2026-12-04)

A first-pass static review of all 38 registrar modules and the complete server.py confirms that the current runtime is a valuable capability source, but it is not safe to ship as a universally configured server without adaptation.

Observed examples:

- server.py hardcodes the test server/desktop identity and desktop SSH username/address. Artifact quarantine uses an absolute state directory under the developer's fixed state directory.
- project workflow modules reference fixed project staging, consolidation and lock paths.
- accelerator/hardware modules reference fixed test-input and working directories.
- VPN/router modules contain the owner's router address and direct network/API calls.
- Desktop, VPS and SSHFS tools contain host addresses/users and SSH or privileged-operation assumptions.
- the developer-operations module is a large control-plane module (3,113 lines in the current snapshot) and directly invokes Docker through /var/run/docker.sock. It cannot be placed in the non-root core container with unrestricted host access.
- audio/NPU, project workflow, hardware, network/VPN and VPS and artifact tools are domain/infrastructure packs, not universally preconfigured capabilities.

This is a preliminary source review, not a complete per-tool security audit. Large modules were sampled in bounded line ranges; every selected module still requires full-file dependency, path, secret, permission and behavior review before import.

### Required product treatment

1. Preserve the supported tool contracts, but separate them into a small core and optional capability packs.
2. Replace developer-specific IPs, usernames, project IDs, absolute paths and credentials with validated per-install configuration.
3. Keep the full tool catalogue stable where practical; report each tool's readiness and missing dependencies instead of silently pretending it is usable.
4. Isolate privileged host/Docker operations behind a separate, narrowly scoped helper. Do not mount Docker socket or host root into the MCP core.
5. Keep project workflow, audio/NPU, hardware, network/router/VPN and VPS, artifact and private infrastructure developer-workflow capabilities optional until their dependencies and security boundaries are documented.
6. Keep the exact source snapshot immutable during admission; portability refactoring happens only in the MCP Lab copy after SOURCE-MANIFEST creation and baseline acceptance.

### MCP SDK boundary

server.py uses FastMCP 1.30.0 private internals (FastMCP._tool_manager and FastMCP._mcp_server) for grouped tools and guarded stdio. Keep the production SDK pinned at 1.30.0 during source admission. A synthetic SDK v2 health/echo POC is not evidence that the actual grouped 41/42-tool runtime works on v2. Any SDK migration must follow actual runtime import and full contract tests.

The server.py entrypoint itself documents stdio-only operation. The baseline separately records a legacy loopback Streamable HTTP transport; v1 remains stdio-first, and the HTTP consumer inventory must be completed before deciding whether an optional HTTP adapter is needed.


### Additional privileged-operation review

A targeted read of the helper-backed modules confirmed several distinct privilege models:

- the admin adapter invokes sudo -n against a root-owned allowlisted helper.
- the hardware inventory adapter invokes a fixed sudo TPM inventory helper.
- the host script runner explicitly describes itself as a host script runner with Docker access, "not a sandbox"; it runs as the core user from a fixed staging/state path and is owner-enrolled.
- the network cleanup adapter uses an owner-enrolled fixed state tree and pinned worker/backup scripts.

These are not equivalent to ordinary MCP tool calls and must not be silently translated into container shell access. For MCP Lab, each such capability must either be backed by a separately installed, minimal host helper with a strict operation allowlist and independent audit/authorization, or remain disabled/unsupported in the default deployment. A privileged helper must not accept arbitrary command, path or script execution.


## Source provenance caveat (2026-12-04)

The desktop Home Lab source mirror explicitly labels `source/SOURCE_MANIFEST.json` and `RUNTIME_INVENTORY_20261130.json` as historical capture inventories, not current source authority. The historical source-manifest entry for `homelab_compose.py` is `cc70fb5051058f3b7cff4959df9dedfbf1b632ebe7039741f647b9b64ac57288` (4,843 bytes); it is not the current source mirror (`28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df`, 17,028 bytes) or the deployed runtime (`62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa`, 7,294 bytes). Do not treat the historical inventory entry as an alternate source baseline. The deployed file independently matches the current deployment manifest; only the selected source differs.

The origin path `/home/core/homelab-mcp` is reported by the Home Lab audit as not a Git repository. The desktop `Home_Lab` checkout is a separate mirror at source commit `1542f75f802a88d3bfcbe46461569c5d9b55d671`; it has unrelated dirty documentation/candidate state. Source acceptance receipts for the hardened Compose adapter are not deployed-parity evidence. The exact historical deployed blob still must be retrieved from the authorized mirror history and independently hash to `62daa...`; until then, preserve both versions and keep admission HOLD.
