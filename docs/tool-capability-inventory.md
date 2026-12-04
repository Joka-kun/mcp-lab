> **Legacy-only reference.** This inventory describes the old Home Lab runtime's 38 registrar entries and historical 41/42-tool surface. It is not the MCP Lab Greenfield product specification, import list or acceptance target. Use it only to discover candidate user needs; every capability must be re-justified against the new product vision and security model. Do not automatically import or register these tools or projects.

# Current tool capability inventory

**Status:** preliminary, read-only review
**Source:** current canonical MCP runtime snapshot, 2026-12-04
**Purpose:** plan a portable product without shipping the developer's host configuration.

The current server has 38 ordered registrar entries. This is not the same as the live MCP tool count: the accepted smoke surface is 41 tools by default and 42 when the optional artifact capability is enrolled.

This is an initial portability map, not a complete security audit. It was produced from the complete server entrypoint, the registration/group map, and bounded first-pass reads of all 38 registrar modules. Large modules still need full-file review. No source was copied or modified during this inventory.

## Public capability groups

The existing public grouped interfaces cover these functional areas. Exact tool names and schemas are preserved in the machine-readable compatibility baseline and must be captured again after source admission.

| Group | Functional scope |
|---|---|
| Host health | Local server and configured remote host health |
| File operations | Project-scoped listing, search and syntax checks |
| Admin metadata | Capabilities, safe listing and metadata |
| Git operations | Status, log and diff |
| Container read | Container list, stats and logs |
| Compose read | Compose validation, service status and port inspection |
| Artifact transfer | Capabilities, chunk upload, status and finalization |
| Network probes | Configured desktop/server route and WAN checks |
| Project environments | Multiple versions and preview environments |
| Accelerator operations | Device, development, workflow, trace, prefix and evaluation operations |
| Network diagnostics | Router read-only diagnostics, connectivity and release checks |
| Hardware inspection | Runtime, harness, native probes, diagnostics and hardware inventory |
| Host maintenance | A small set of explicitly named maintenance operations |

## Registrar inventory

The 38 entries below are functional descriptions, not a final tool-to-pack mapping. Personal project names, hostnames, usernames, IP addresses and file paths are intentionally omitted from this product-facing document.

| Entry | Provisional pack | First-pass portability/security signals | Required treatment |
|---:|---|---|---|
| 01 | Host/network health | Fixed endpoint and SSH assumptions | Per-operator target configuration and SSH trust. |
| 02 | Host maintenance | Fixed system configuration path; subprocess operations | Optional host pack; explicit allowlist and path policy. |
| 03 | Privileged administration | Calls sudo against a root-owned allowlisted helper | Separate minimal host helper; never sudo inside core container. |
| 04 | Container operations | Compose subprocess logic; no personal endpoint found in sampled range | Candidate for generic core after full path/permission review. |
| 05 | VPS routing | Fixed address and SSH | Per-operator target and SSH identity configuration. |
| 06 | Router WAN | Multiple fixed addresses and SSH | Per-operator network configuration and credentials. |
| 07 | Project workflow commands | Fixed staging, consolidation and lock paths; subprocess | Optional project pack; project-local state/configuration. |
| 08 | Artifact transfer | Project identity, file-origin and state requirements | Optional pack; per-install project registry and storage roots. |
| 09 | Hardware/accelerator workflow | Fixed test-input and working directories; subprocess | Optional pack; validate software and paths. |
| 10 | Remote filesystem recovery | Fixed remote endpoint, helper path and helper hash | Optional pack; operator-provided SSH target and pinned helper. |
| 11 | Project environment v1 | Fixed endpoint/path and SSH | Optional pack; parameterize target and project root. |
| 12 | Project environment v2 | Fixed endpoint/path and SSH | Optional pack; parameterize target and project root. |
| 13 | Project environment v3 | Fixed endpoint/path and SSH | Optional pack; parameterize target and project root. |
| 14 | Project preview environment | Multiple endpoint/path references and subprocess | Optional pack; review preview safety and write scope. |
| 15 | Release workflow | Fixed deployment input path | Optional pack; operator-defined project root and release policy. |
| 16 | Credential broker | Fixed state path | Optional pack; use project-local secret storage. |
| 17 | Accelerator development | Fixed paths and SSH | Optional pack; parameterize host and workspace. |
| 18 | Accelerator workflow | Multiple addresses/paths, SSH and privileged operations | Optional pack; isolate host actions and credentials. |
| 19 | Trace analysis | Fixed state path | Optional pack; project-local state. |
| 20 | Prefix processing | Fixed state path | Optional pack; project-local state. |
| 21 | Offline workbench | Fixed paths and SSH | Optional pack; local/remote workspace configuration. |
| 22 | Release packaging | Fixed state path | Optional pack; project-local state and release policy. |
| 23 | Quality/evaluation pipeline | Fixed state path | Optional pack; project-local state. |
| 24 | Project-root management | Fixed project-root assumptions and privileged operation | Optional pack; explicit project root and host helper. |
| 25 | Router read-only operations | Fixed router addresses and SSH | Optional pack; operator-supplied router endpoint and auth. |
| 26 | Router operations | Fixed router API address and direct network calls | Optional pack; per-install endpoint/token and strict operation allowlist. |
| 27 | Project source management | Project path assumptions and subprocess | Optional pack; project-local configuration. |
| 28 | Hardware test workflow | Fixed paths, SSH and privileged operations | Optional pack; separate host capability boundary. |
| 29 | Hardware transport | Fixed paths and subprocess | Optional pack; project-local configuration. |
| 30 | Native hardware probe | Fixed paths and subprocess | Optional pack; validate target hardware and paths. |
| 31 | Hardware diagnostics | Fixed path and subprocess | Optional pack; configurable workspace. |
| 32 | Hardware inventory | Fixed sudo inventory helper | Optional host helper; read-only and hardware-specific. |
| 33 | Host script access | Owner-enrolled host script runner with Docker access; explicitly not a sandbox | Do not enable by default; redesign as fixed allowlisted operations or keep unsupported. |
| 34 | Project cleanup/archive | Owner-enrolled fixed state and pinned workers | Optional pack; project-local state, explicit archive/restore tests. |
| 35 | Local LLM daemon | Fixed endpoint/path and SSH | Optional pack; operator-defined endpoint and auth. |
| 36 | Developer operations/control plane | 3,113 lines; directly invokes Docker via /var/run/docker.sock | Separate developer-operations pack; never mount Docker socket into core. |
| 37 | Desktop diagnostics | Fixed desktop address, SSH and privileged operations | Optional pack; operator-provided host identity and narrow helper. |
| 38 | Network backup | Fixed path and SSH assumptions | Optional pack; configurable backup root and restore qualification. |

## Initial pack proposal

1. **Core:** protocol server, safe health/read-only diagnostics, project-scoped files and Git where path policy is proven.
2. **Container operations:** Compose validation/status and read-only Docker inventory; mutating Docker operations require a separate privilege decision.
3. **Network infrastructure:** router, VPN, VPS, SSH and desktop operations with operator-supplied endpoints and credentials.
4. **Artifacts/projects:** project identities, file references, artifact upload and quarantine with per-install storage.
5. **Specialized workflows:** project, accelerator, hardware and local-LLM integrations.
6. **Developer workflow:** source control, task tracking, specification, code-index and related tooling.

A full profile may install all packs, but tools must report READY, NEEDS_CONFIG, NEEDS_CREDENTIALS, NEEDS_HOST_HELPER or UNSUPPORTED. A tool must never silently use the developer's personal endpoints or project paths.

## Hard security boundary

The current source contains multiple privilege models:

- root-owned allowlisted helper invoked through sudo;
- fixed hardware inventory helper;
- owner-enrolled host script execution as the core user with Docker access;
- direct Docker socket use by the developer-operations control plane.

These must not be collapsed into a broad privileged container. Each enabled host capability needs an explicit principal, named operation allowlist, argument/path validation, timeout/output bounds, audit record and negative authorization tests. Otherwise it remains disabled.

## Next review steps

- [ ] Read every selected registrar module in full, including all remaining pages of long modules.
- [ ] Capture exact 41/42 MCP tools/list catalogue and bind it to the admitted source manifest.
- [ ] Map every public tool to its implementation, module, capability, pack, dependencies, environment variables, paths, credentials and read/write/privileged behavior.
- [ ] Identify dead, superseded or duplicate modules only after confirming registrar and indirect-import consumers.
- [ ] Decide which specialized packs are generic enough to ship and which remain optional.
- [ ] Parameterize personal values in the MCP Lab copy only, after exact source admission.

## Focused source review: consolidation candidates (2026-12-04)

Five registrar modules were read completely from the canonical source, and the server registration/group map was checked against the pinned server SHA-256. No scripts or tools were executed. Findings below are narrower than a complete runtime audit.

| Entries | Evidence | Recommended simplification / acceptance gate |
|---|---|---|
| 11–13 | Three versioned environment adapters, each 61 lines (183 total). Identical SSH option set, validation structure, hash-pin check, subprocess invocation, timeout and JSON parsing. The registered versioned operations remain distinct. | After source admission, share one fixed-operation runner and retain the three operation identifiers and version-specific pins until actual consumer/contract tests justify retirement. Do not expose a caller-supplied command, target, script or hash. |
| 13 | The tool description advertises a different confirmation token from the actual accepted run token. | Correct the description in the imported copy after capturing the original catalogue; test the accepted token and rejection of incorrect tokens. Record intentional contract delta rather than bypassing the parity gate. |
| 11–13 | Remote script pin is enforced via Python assert; script is read once for hashing and reopened for execution. Run timeout is 325 seconds, greater than the recorded hosted tunnel deadline. | Fail closed with an explicit check against the same immutable bytes used for execution; qualify owner-controlled helper and SSH identity. Bound subprocess output and align synchronous deadline; defer long jobs to an existing scoped job facility only if needed. |
| 03 | Privileged admin adapter invokes a fixed sudo helper; request-size ceiling is 1 GiB and stdout is buffered. Write handlers depend on the developer-workflow tracking module. | Keep admin optional and fail closed without helper; use bounded request/response sizes. Preserve audit/task semantics on writes; do not treat the helper or tracking module as disposable without end-to-end authorization tests. |
| 32 | Public hardware inventory calls a fixed sudo helper with a sanitized environment; response size and receipt are checked after buffered execution. | Keep optional read-only capability, no generic shell or sudo. Test missing helper, malformed receipt, timeout and bounded output. |

The three environment adapters are the first concrete code consolidation candidate, not three proven dead modules. Use standard-library subprocess/json and existing OpenSSH; no new runner framework or gateway. Preserve distinct operation-specific authorization and registration. The remaining 33 registrar entries still need complete source review; indirect modules and selected candidate-only modules must also be audited before admission. Do not copy developer-specific identifiers, addresses, script paths or credentials into the distributable package.

## Developer workflow pack: source-based decomposition (2026-12-04)

Reviewed the main 3,113-line developer-operations module across paginated ranges (including the initially truncated range), the complete 132-line resource policy and the beginnings/interfaces of four supporting modules (492, 724, 133 and 36 lines). The six-file footprint is 4,630 lines, not the complete transitive dependency closure. Some supporting modules were sampled, not exhaustively audited. No native command or production mutation was performed.

| Existing responsibility | Existing native owner / proposed disposition |
|---|---|
| Task identity, status, dependencies, ready queue | Beads CLI and native data; retain its structured output and project-scope checks, not a second task database. |
| Spec validation, change creation and archive | OpenSpec native CLI; keep file admission and verified archive evidence, avoid reimplementing spec semantics. |
| Graph queries, index generation and path coverage | codebase-memory-mcp native CLI; retain committed-source freshness and coverage checks. Never treat a successful indexing exit code as complete coverage. |
| Git status, history, tree construction, commit publication | Git; preserve explicit path selection, private index where necessary and compare-and-swap branch publication. |
| Workflow proof | MCP Lab-specific binding of task, selected source hashes, tests, commit, index and acceptance. Keep these invariants and test them independently of upstream tools. |
| Native tool execution | Existing Docker/Compose and bounded subprocess policy. Do not mount Docker socket in the MCP core. Evaluate fixed project-local jobs first; any host helper must remain separately enabled and operation-scoped. |
| Historical receipt repair, one-off retirements, pilot-specific routing | Compatibility/migration-only candidates, not default product features. Keep the existing source and audit history; remove from the distributable default only after proving dependencies and fresh-install behavior. |

Concrete observations: import-time reads of historical qualification evidence and hardcoded state/project roots prevent a clean install from being inferred from successful deployment on the original host. Versioned dispatch layering and dynamic legacy bindings require explicit consumer tests before consolidation. The resource module already provides a selector-based bounded subprocess capture and scoped container cleanup; reuse or simplify this boundary rather than creating another executor. Its 1 GiB receipt/Git output ceilings are not necessarily safe for a small container; choose operation-specific limits from measured fixture sizes. Do not remove locking, receipt validation, process-group cleanup, or source/commit freshness checks simply to reduce lines.

### Minimal target and acceptance

- Optional developer workflow pack, not a mandatory always-running microservice. Beads, OpenSpec and codebase-memory-mcp remain independent pinned native components; Superpowers remains optional agent-side guidance, not a daemon.
- Single validated operation dispatcher and one configured project/state root. On a new installation initialize only the state required by enabled features; no dependency on original owner qualification files. Preserve public tool contracts for the full migration profile, and return explicit unconfigured/unsupported readiness for unavailable optional capabilities.
- One thin native invocation path; use native commands for task/spec/index semantics. Retain the engineering acceptance chain and default-deny path/privilege policy. Do not implement generic shell/remote Docker access.
- First vertical slice: clean synthetic project, task create/list/dependency, OpenSpec validate, admitted Git snapshot, native index and coverage, then one scoped test/commit/index acceptance. Test concurrent unrelated writes, stale head/index, invalid paths, timeout, malformed output, missing backend and rejected task close. Verify no real project or production container is touched.
- Measure line/dependency count, peak RSS, native job count and elapsed time before and after against the same fixture. No deletion or performance improvement is claimed until these tests pass.

The actual source has not yet been imported into MCP Lab. This section is a decomposition and acceptance plan, not an implemented refactor. Existing native versions are recorded as source defaults (Beads v1.3.4, OpenSpec v2.2.0, codebase-memory-mcp v0.12.1, Superpowers v7.0.2); independently qualify exact releases and license/asset provenance before adding an optional pack to the product lock. Do not auto-upgrade them during parity migration.

## Follow-up evidence from deployed code (2026-12-04)

- Read-only listing of the deployed runtime found 56 Python modules. The deployed `server.py` is 504 lines and its SHA-256 matches the pinned server checkpoint. Its annotated literal `REGISTRATIONS` table contains 38 ordered entries, dynamically imported using `import_module`; direct import scans alone would miss these edges.
- Fully read three 61-line versioned project-test adapters (entries 11–13). Their SSH/hash-check/JSON-result and action validation logic is nearly identical; keep version-specific pinned digests, explicit confirmations, tool names, timeouts and behavior. One adapter's documentation says STAGING while its actual run confirmation says POSTRESTART. Reconcile documentation and behavior explicitly after source admission; never relax confirmation. Consolidate only in an admitted copy, with negative authorization and schema/behavior parity tests.
- Reviewed the full 149-line Compose adapter and 133-line developer-runtime indirection module, plus the first 300 of 388 worker lines. Compose has a fixed default project path and subprocess operations; the indirection module lazily imports the primary runtime. Neither can be deleted solely from the registrar table. Preserve worker path guards and atomic writes.
- Earlier mini-PC source access was outside the connector's approved read scope; subsequent desktop source inspection found the expected selected inventory and reviewed the selector. Deployed runtime evidence alone is not source parity. No source was copied or production modified.

## Compose adapter source/deployment divergence (2026-12-04)

2026-12-04: read-only actual source hash audit of all 56 selected modules (50 runtime + six candidate-only) against the unchanged deployed manifest SHA-256 6cd383f0ad6b8205ce18d10ff7f6c989c3d55df8c684248e9be1a6797672517e: 55/56 match; only homelab_compose.py differs. Desktop source 434 lines, SHA-256 28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df; deployed 149 lines, SHA-256 62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa, matches manifest. Read both versions; source adds directory-FD/no-follow reads, exact-byte Compose input snapshots, path/fingerprint checks, and retains four named public handlers. This is source/deployment divergence, not dead code. HOLD admission: choose reviewed baseline with explicit source history and tests; never silently repin or deploy, and do not delete the security checks. Subsequent independent deployed-file read-only audit matched 56/56 SHA-256 hashes and the exact inventory; the desktop source adapter passed syntax validation. Gitleaks, atomic source/deployed qualification and discovery remain pending. See [runtime baseline](architecture/current-runtime-baseline.md) for evidence.

The 285-line increase is not evidence of waste: the source snapshot protects the path and input selection boundary. Assess the exact guarantees of directory pinning, file snapshots, service scoping and Compose secondary inputs (includes, env files, bind paths), bound subprocess output, and use synthetic race, symlink, invalid project/service and authorization tests. Native Compose owns Compose semantics; do not reimplement YAML execution or grant core Docker socket access. No behavioral equivalence or performance gain claimed.

## Proven Compose history and planned consolidation

The divergent module is not unexplained or obsolete. Home Lab tasks hl7565c2b-tfu and hl7565c2b-018 have accepted engineering receipts linking deployed baseline → path containment → transactional deployment, including the selector change. See [migration history](migration.md#review-of-the-compose-source-transition-2026-12-04). The 532-line test source includes 30 observed test methods; preserve them as evidence, not as shipped runtime modules. Use an independently recovered historical Git blob for the deployed baseline, then separately qualify the accepted hardening. Do not replace either version in production or claim a code reduction before the negative tests pass.

## Focused review: VPS and router adapters (2026-12-04)

Four source modules were read directly from the Home Lab checkout and passed non-executing Python syntax checks. No module was executed and no router, VPS or production configuration was changed.

- `homelab_vps_route.py` (127 lines) and `homelab_vps_router_wan.py` (120 lines) are fixed SSH launchers for two different pinned probe scripts. Both target the desktop through hard-coded `admin@192.168.2.50`, pin the remote script by SHA-256, use fixed bootstrap code, and return `STARTED_NOT_FINISHED` / `STARTED_NOT_COMPLETED` rather than claiming the probe passed. They write timestamped evidence/log files and generate real network traffic; the router-WAN probe may download up to 3 × 10 MB, while the desktop route probe documents up to roughly 300 MB. They do not edit router configuration, but they are not side-effect-free read operations.
- The `homelab_vps_route.py` module header still says it is not registered, but `server.py` includes it in `REGISTRATIONS` and maps it to `lab_vps_probe.desktop_route`. Correct this stale provenance comment in the admitted copy; do not remove the tool based on that header.
- These two launchers share a small fixed remote-job pattern, but their targets, pinned script hashes, confirmations, timeouts, outputs and side effects differ. A small internal `start_pinned_remote_job` helper may remove duplicated SSH/JSON boilerplate after admission; keep the two public tool contracts and their independent pins/confirmations. They belong in an optional network-probe pack, not the core runtime. Replace hard-coded host/user/path values with validated per-install configuration, never caller-supplied commands or paths.
- `homelab_vpn_router_read.py` (77 lines) is a narrow read-only OpenWrt health/inventory bridge. It uses an owner-enrolled SSH key and known_hosts file, fixed target `root@192.168.2.1`, a two-action allowlist, strict host-key checking, file ownership/mode checks and a projected response schema. Preserve this as a separate read-only capability; externalize the target and secret paths per installation.
- `homelab_vpn_router_ops_v2.py` (340 lines) is a distinct high-risk router operations adapter. It contains a fixed-name/SHA-256/confirmation-gated root script runner, a token-authenticated local router API client with redirect/proxy disabled, response-size/schema checks, and asynchronous workers with bounded operation allowlists and state receipts. It includes mutating worker operation identifiers (`google-repair`, `policy-update`), but the public wrappers currently reject or omit them; a source-wide literal search found no other call sites. Treat these as dormant/unreachable through the registered MCP API, not as approved active capabilities. Do not delete until any owner-only/manual workflow is ruled out.
- In `lab_vpn_release`, an initial action map containing reconcile/flush/restart entries is immediately overwritten by a read-only action map; the earlier entries and the later `fix, dry` branch are unreachable for the current action set. This is a concrete dead-code candidate for the imported copy after negative tests and a call-site check, not permission to edit the live Home Lab source.
- `server.py` groups `router_read`, `google` and `release` under `lab_vpn_diagnostics`, while `lab_vpn_router_ops` and `lab_openwrt_admin` remain separate. Preserve that distinction: the read-only diagnostics group must not inherit the root script runner or write-capable router operations.

Portability decision: network probes, router diagnostics and router administration are optional capability packs. The generic core must not ship with the original owner's IPs, SSH usernames, private key paths, router token path or VPN project path. Router administration must be disabled by default and separately enrolled, confirmed, audited and tested. This review is partial; the remaining registrar modules still need the same privilege, dependency, configuration and side-effect audit.
## Focused review: privileged admin and host-maintenance adapters (2026-12-04)

The following files were read directly from the Home Lab source checkout. `homelab_admin.py`, `homelab_maintenance.py`, the FD helper candidate and its test file passed syntax checks. The regression tests were not executed; no helper was installed, no Docker command was run, and no production file or service was changed.

| Component | Actual execution requirement | Finding and disposition |
|---|---|---|
| `homelab_admin.py` | `sudo -n` plus `/usr/local/libexec/homelab-admin` and its root-owned policy/audit paths. | The helper is external to `source/runtime` and is not included by MCP Lab's runtime-only import. The current MCP Lab image contains neither `sudo` nor the host helper. This pack cannot work inside the current container as imported. It also imports `tracked_project_write` from the 3,113-line `homelab_ai_dev.py`, creating an unnecessary dependency from privileged file operations to the optional developer workflow pack. Extract the small audit contract or use the helper's own audit receipt; keep this pack disabled until a separately installed host-side helper is designed and qualified. |
| Installed `homelab-admin` helper | Root-owned, invoked with no free-form command arguments; allowlisted roots, path denylist, atomic replacement, backups, audit records and bounded input/write sizes. | The source manifest records the installed helper, but the helper is not part of the 56-file runtime selection. The matching source candidate is preserved outside runtime. It must be treated as a separately versioned privileged component with its own checksum, installer, policy file and tests, not silently assumed to accompany the MCP server. |
| `homelab_admin_helper_fd_candidate.py` | Candidate root helper using directory file descriptors, `O_NOFOLLOW`, path-component pinning, locking and atomic replacement. | More robust against parent-directory/symlink races, but it is a 687-line unqualified candidate, not the installed helper. Its `MAX_READ` is 1 GiB while `MAX_INPUT` is 280 KiB and `MAX_WRITE` is 128 KiB; the candidate tests explicitly preserve the 1-GiB read limit. Reassess that limit against real use cases before adoption; prefer a small bounded read or a streaming interface over loading gigabytes into memory. The 264-line test file exists but has not been run in this audit. |
| `homelab_maintenance.py` | Host Docker CLI and access to the Docker daemon; some actions use `docker exec -u 0`. | The three tools are owner-specific maintenance actions: change permissions in a named container, remove a named container/image while preserving volumes, and retire pinned index generations for a fixed project list. They are not generic runtime capabilities. MCP Lab intentionally includes neither Docker CLI nor `/var/run/docker.sock`; these tools will fail in the target container. Do not mount the Docker socket into the core. Move these actions to an optional host-side allowlisted helper or keep them outside the friend-facing product. |
| `homelab_ai_dev.py` | Explicit Docker socket access (`/var/run/docker.sock`) plus host project paths and developer tooling. | This is an optional maintainer/developer pack, not a core runtime dependency. Docker socket access is effectively host-root authority. Keep it outside the default container; replace individual project-tracking/spec/indexing functions with Beads, OpenSpec, Codebase Memory and the official GitHub MCP server where their contracts match. Any remaining Docker operations require a narrow host-side adapter, never a general socket mount. |

## Focused review: artifact transfer, quarantine and filesystem workers (2026-12-04)

Read-only review of the deployed/source mirror's `server.py`, `homelab_artifact_tools.py`, `homelab_artifact_worker.py`, `homelab_worker.py` and three artifact candidate modules. The 9 reviewed runtime modules and 8 candidate modules passed Python syntax checks; three artifact test files also passed syntax checks. No module behavior was executed, no candidate tests were run, and no source, service, tunnel, desktop or production configuration was changed.

| Source file | Observed identity | Disposition |
|---|---|---|
| `server.py` | 20,317 bytes / 504 lines; SHA-256 `bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286` | 38 ordered registrar entries; conditionally activates the artifact quarantine/file-reference path. |
| `homelab_artifact_tools.py` | 10,352 bytes / 195 lines; SHA-256 `ea575f6b1cb4c728c68b01fb0e3db0f5b3606912676f261a525c57fd9b30b5f4` | Base grouped artifact tool and optional quarantine dispatcher. |
| `homelab_artifact_worker.py` | 11,451 bytes / 265 lines; SHA-256 `928522bb9d4f3a70e51d03dd813d888bb1e98000cf77e8d1d5701d34f5fb5bf3` | Legacy remote PDF/image transfer worker. |
| `homelab_worker.py` | 16,726 bytes / 388 lines; SHA-256 `5ff50b5670bba28376cd17e0631904fcb794e1a0d52fe42adc4b14cb5bee5a7a` | Separate general filesystem worker with its own host roots and path policy. |
| `homelab_artifact_intake_candidate.py` | 21,589 bytes / 442 lines; SHA-256 `be3f815542f936fee908a5228596300f19b417f22b64c3610d44f8d5e54e312b` | Conditionally imported bounded binary intake. |
| `homelab_artifact_file_reference.py` | 15,755 bytes / 327 lines; SHA-256 `2a514cf6471eaaea6ea9a059cd1ad0573d69c8ef8fe82459438d3ead3ed02ce3` | Conditionally registered HTTPS file-reference importer. |
| `homelab_artifact_reservation_candidate.py` | 30,749 bytes / 578 lines; SHA-256 `7cf9115b281ee4e961fad2effc71103ce841a7aeeed1569253a0e7cdb020844f` | Conditionally imported private reservation/quota store. |

### Existing registered artifact interface

- `server.py` registers `homelab_artifact_tools.register_artifact_tools`. The `lab_artifact` grouped interface exposes four legacy operations: capabilities, upload chunk, status and finalize.
- `homelab_artifact_tools.invoke_artifact` serializes the operation request to stdin, but also reads and Base64-encodes the complete local worker source (11,451 bytes) into a remote `python3 -c exec(...)` command on every SSH call. The SSH target is hard-coded as `admin@192.168.2.50`; the worker destination root is hard-coded as `/home/admin/project`. SSH uses batch mode, strict host-key checking, identities-only and a connection timeout, and the worker code is not supplied by API callers. This is nevertheless an owner-specific transport with repeated source transfer and remote code execution, not a portable friend-ready adapter.
- The legacy worker accepts PDF and raster-image extensions, stages bounded 48 KiB chunks (24 MiB maximum file), verifies the requested SHA-256 and basic file signature, and requires the exact previous SHA-256 before overwriting an existing file. It writes only under the fixed desktop project root and does not extract archives or execute payloads.
- Its destination guard uses path-based symlink checks followed by later parent creation and file replacement; unlike the newer quarantine candidate, it does not anchor every path component to directory file descriptors. Treat it as a compatibility path and do not extend its write surface without a race-focused review.
- The general `homelab_worker.py` is a distinct filesystem adapter. Its read/write roots and denied path segments are host-specific; it must not be merged into the binary artifact worker merely to reduce file count. Keep the two permission policies separate and externalize their roots for a distributable pack.
- The legacy artifact worker's finalizer reads all chunk files into a list and joins them into one complete byte string before validation/write. With a 24 MiB file cap, peak memory can approach two full copies plus chunk objects. A later admitted copy can stream ordered chunks into a same-directory temporary file while incrementally checking SHA-256 and format boundaries, then atomically replace; retain the current cap and backup/overwrite contract until fixture-based tests pass.

### Conditional quarantine and native file-reference path

- The base `lab_artifact` group is registered unconditionally. Separately, `server.py::_register_artifact_quarantine` activates only when `HOMELAB_ARTIFACT_PROJECT_ID` is configured. It then conditionally imports `homelab_artifact_reservation_candidate`; if `HOMELAB_ARTIFACT_FILE_HOSTS` is also configured, it imports `homelab_artifact_file_reference` and registers `lab_artifact_import`.
- The quarantine extension adds six operations to the existing grouped artifact tool: reserve, upload chunk, status, finalize, cancel and release completed. The separate file-reference tool accepts an authorized file reference, validates a configured HTTPS host allowlist, downloads to an anonymous `O_TMPFILE` spool, checks size/type/digest/deadline and reauthorizes the project before staging. The quarantine path retains ZIP/APK/IPK as inert bytes; it does not extract or execute them. Container signatures are format guards, not signature authentication or proof of archive safety.
- The reservation/intake candidates use private owner-owned roots, directory file descriptors, `O_NOFOLLOW`, locks, bounded chunk/session/byte quotas and explicit project authorization. They are conditionally imported support modules, not dead files. Preserve them in the optional artifact capability pack; keep them out of the default profile/image unless that pack is enrolled.
- **Blocking internal contract mismatch (read-only source comparison; not executed):** `homelab_artifact_file_reference.build_importer` calls the supplied dispatcher with operation `stage_batch` and a tuple of raw chunk bytes. `homelab_artifact_tools.build_quarantine_dispatch` accepts only `reserve`, `upload_chunk`, `status`, `finalize`, `cancel` and `release_completed`; it has no `stage_batch` route. The same dispatcher is passed directly to `build_importer` from `server.py`, so an enrolled file-reference import reaches an unknown-operation failure on its first batch. The reservation store already implements private `put_batch(project_id, session_id, first, parts)` with a 64-chunk ceiling. Add a strictly validated **internal-only** `stage_batch` adapter to `put_batch`; do not expose it as a new MCP tool or fall back to repeated Base64 chunk calls. Add tests for byte lengths, batch range/duplicates, wrong project, expired/cancelled reservations and quota accounting before enabling the importer.
- The importer uses 48 KiB chunks and batches up to 64 (3 MiB per batch); a 1 GiB object can require 21,846 chunk files and up to 342 batch operations. The private `put_batch` path deliberately amortizes directory synchronization across a batch. Keep this internal batch path; measure disk I/O and recovery behavior before changing chunk size or bypassing the reservation state machine.
- The reservation, intake and file-reference modules are physically in `source/candidates`, not the selected `source/runtime` set. Optional startup imports them only when `HOMELAB_ARTIFACT_PROJECT_ID` / `HOMELAB_ARTIFACT_FILE_HOSTS` are configured. Do not set those variables in a deployment until all required candidate modules are explicitly admitted into the runtime manifest/image and a clean-start test proves both the 41-tool default and intended 42-tool artifact profile.
- Authorization currently imports `get_project` from the large `homelab_ai_dev` module and requires a stable project ID. This is a portability coupling: the distributable artifact pack should depend on a small configured project-authorization interface, not the original owner's full developer-workflow module. The owner namespace digest in the reservation store is a namespace value only; it is not authentication. Preserve the existing tunnel/session and project authorization boundary.
- The base artifact worker and quarantine/file-reference path are distinct workflows. Do not merge `homelab_worker.py` (general filesystem access across the mini/desktop roots) with the binary artifact worker merely to reduce file count; their path policies, destinations and privilege boundaries differ.

### Product disposition

- For MCP Lab, the desktop PDF/image transfer should be an optional capability pack with explicit per-install host, username, worker path, project root and readiness checks. Never ship `admin@192.168.2.50` or `/home/admin/project` as defaults for other operators.
- Prefer installing one reviewed, hash-pinned remote worker once and invoking a fixed remote path over strict SSH, rather than retransmitting and executing its full source on every call. Benchmark SSH startup and transfer latency before adding connection multiplexing; do not weaken host-key checking or accept caller-supplied commands/paths.
- Keep quarantine/file-reference support disabled unless the operator configures a stable project ID, private state roots and an explicit HTTPS host allowlist. Report `NEEDS_CONFIG` when absent; do not silently substitute the developer's project registry.
- No artifact source was deleted. The three support modules are referenced by the optional startup path but physically reside in `source/candidates`, not the selected runtime tree: `homelab_artifact_intake_candidate.py`, `homelab_artifact_reservation_candidate.py` and `homelab_artifact_file_reference.py`. Enabling the environment flags before explicit candidate admission can fail at startup; after admission, the missing `stage_batch` bridge still blocks the importer. Keep it disabled until both gates and recovery tests pass. The legacy worker remains part of the current registered capability. Retire it only after independent 41/42-tool contract, data-preservation and rollback acceptance.

### Shared worker and maintainer boundaries

- `homelab_extended.py` (119 lines) invokes the separate 16,726-byte `homelab_worker.py` over SSH to the fixed desktop `admin@192.168.2.50`, base64-encoding and retransmitting the complete worker on every desktop request (about 22.3 KiB before the JSON payload). The worker is shared by MyJustice and two Olympus modules; do not delete it or merge its path policy into the binary artifact worker. Prefer one versioned, SHA-pinned desktop helper and bounded JSON requests over the existing strict-host-key channel.
- homelab_extended.lab_capabilities advertises reads up to 1024 MiB; this matches homelab_worker.file_read, which streams and hashes up to 1 GiB while returning at most 32,000 characters. The separate read_data helper used by text-search/replace paths has a 2-MiB cap. This is a high I/O/time allowance, not a 1-GiB in-memory response. Keep the two limits distinct and test them separately. Writes are capped at 128 KiB (256 KiB for the My Justice root). lab_docker_restart is mutating and accepts any regex-valid container name plus caller-supplied RESTART confirmation; confirmation text is not an authorization boundary. Gate it behind an optional host pack and per-install container allowlist.
- `homelab_sshfs_recovery.py` is a registered 69-line fixed-action tool for one desktop mount. It pins a separate helper by SHA-256, permits inspect or exact-confirmed recovery, and uses strict-host-key SSH. Keep it in an optional desktop-integration pack and externalize target/helper paths while retaining immutable helper verification.
- `homelab_source_readmit.py` is a 517-line maintainer utility, not imported by `server.py`; source-wide runtime search found references only in its deployment wrapper, tests and candidate workflow. It verifies descendant Git HEAD, admitted blob hashes, exact snapshot path set, secret scan and index coverage, then transactionally updates sidecars with backups and a committed receipt. It is not dead code, but belongs in maintenance tooling rather than the friend-facing runtime image.
- `homelab_resources_v1.py` centralizes heavy-job locking, selector-based bounded subprocess capture, process-group termination and exact scoped container cleanup. Its receipt, snapshot and default Git-stdout ceilings are each 1 GiB. Preserve the locking and cleanup behavior, but replace generic ceilings with operation-specific limits derived from measured fixtures before import.

### Additional operational risks and cleanup candidates

- homelab_worker.command, homelab_extended.invoke, homelab_artifact_tools.invoke_artifact, homelab_maintenance._docker and homelab_admin.call use subprocess.run with capture_output=True and truncate or parse output only after the child exits. A presentation cap does not bound peak memory. Reuse or extract the selector-based bounded-capture pattern from homelab_resources_v1.py, with operation-specific byte limits and process-group timeout/cleanup.
- These child processes also inherit ambient process environment. Git can be redirected by GIT_DIR, GIT_WORK_TREE and GIT_CONFIG_*; Docker by DOCKER_HOST, DOCKER_CONTEXT and DOCKER_CONFIG; SSH inherits HOME, agent and other environment settings. Use explicit allowlists and fixed endpoints; never pass tunnel API keys into child processes.
- The generic Docker restart action has no server-side container allowlist. Keep it outside core; an operator must configure exact allowed container names and use a separately enrolled host-side authorization boundary.
- The artifact reservation store allows 128 sessions, a 1-GiB file, 2 GiB total reserved bytes and a 3,600-second TTL. cancel and expiry preserve staged bytes/quota; only release_completed after verification of the retained object frees completed staging. There is no cleanup path for incomplete/expired sessions, so abandoned sessions can exhaust the quota and session slots. Before friend-facing enablement, add an admin-only recovery path with dry-run inventory, owner/project/digest checks, age threshold, audit and explicit confirmation; never auto-delete unverified data.
- The optional HTTPS file importer is synchronous with a 3,600-second transfer budget. Verify this against the real MCP/tunnel request deadline; if the transport cannot keep a request open that long, use an existing scoped job/poll pattern or lower the file cap and deadline.
- The legacy `homelab_artifact_worker.status` calls `safe_transfer_dir`, which calls `require_staging` and creates the shared staging root even when the requested transfer does not exist. Separate a read-only path check from the create-on-upload path so `status` has no filesystem side effect.
- homelab_artifact_group_binding.py (88 lines) is a hash-gated one-off server patcher tied to an older server.py SHA. It is not imported by the current server and is absent from scripts/migrate_runtime.py:CANDIDATES; exclude it from the distributable runtime and candidate snapshot. Preserve the source copy until provenance cleanup is complete.
- Structural scan of remaining candidate-only modules: homelab_archive_custody.py (1,198 lines; reversible data-only archive custody), homelab_git_receipts_candidate.py (273 lines; MAX_OUTPUT=1 GiB), homelab_stage3_readonly_candidate.py (281 lines; MAX_RECEIPT=1 GiB) and homelab_scoped_router_candidate.py (28 lines; hard-coded pilot project ID). They are not public registrations; keep them out of the default runtime, qualify only when their specific optional feature is required, and reduce oversized caps before enabling. This is a structural/syntax pass, not a full behavioral audit.
## Focused review: Docker Compose and host filesystem boundary (2026-12-04)

The selected `homelab_compose.py` source was read in full (17,028 bytes / 434 lines, SHA-256 `28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df`). The deployed 7,294-byte / 149-line file (SHA-256 `62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa`) independently matches the deployed manifest. The exact historical deployed Git blob is still not recovered; do not overwrite either copy or infer parity from accepted source receipts.

- The source adapter has four public handlers: `lab_compose_validate`, `lab_compose_ps`, `lab_compose_port` and `lab_compose_apply`. The server groups only validate/ps/port into the read-only `lab_compose_read` facade; apply remains a separate mutating tool. This is a good boundary; preserve it.
- The 434-line source's additional helpers are referenced by the four handlers; no obvious dead function was found in the read-only source scan. The extra code provides directory-FD/no-follow path traversal, exact Compose/override byte snapshots, input fingerprint checks, bounded subprocess output and timeouts. The 285-line increase over deployed is security/provenance work, not an automatic deletion target.
- Compose semantics remain delegated to the native `docker compose` CLI; the adapter does not implement a second YAML execution engine. The apply handler is a one-service `up -d --no-deps --no-build` action with explicit confirmation; it does not issue `down` or volume deletion. Review pull behavior before generalizing: `--pull never` is applied only to selected special services, while other services inherit Compose defaults.
- The adapter still contains owner-specific project roots (`/olympus`, `/srv`), a default project, Hermes override context and a special `fcc-provider-scope` recreate rule. These must become validated per-install configuration and a declared service policy; never carry the developer's roots or service names into a friend install.
- The MCP Lab core image intentionally has neither Docker CLI nor Docker socket access. This adapter cannot simply be imported into the default container. Any future Compose-management capability needs a narrow host-side helper with fixed named operations, service allowlists, explicit authorization and audit; do not add a general Docker socket mount.
- No Compose or filesystem source was modified or deleted. The filesystem worker remains a separate optional host capability with its own roots, write policy and tests.


## Focused review: AI developer workflow pack and eager-import dependencies (2026-12-04)

Read-only review of `homelab_ai_dev.py`, its two stage modules and the shared resource wrapper. No tool was executed; no Home Lab source, project state, Docker service or production configuration was changed.

| Module | Observed identity | Role |
|---|---|---|
| `homelab_ai_dev.py` | 220,410 bytes / 3,113 lines; SHA-256 `44fde516c86d0edaf4010f13348468f36cc867be5927fdccc34d452664dfaa32` | Registers one broad `lab_ai_dev` action-dispatch tool. |
| `homelab_ai_dev_stage2.py` | 32,746 bytes / 492 lines; SHA-256 `e643f7ec59e33f96e58e9217a2d63f6e0319224f655134886fe03ff1d7e396a5` | Task/spec/source qualification and role checks. |
| `homelab_ai_dev_stage3.py` | 58,160 bytes / 724 lines; SHA-256 `1a04e1abe179156e6db6e2a86524d9093639b835900415695b8420b0a13ba3f6` | Source admission, staged snapshot, scanner qualification and workflow receipts. |
| `homelab_resources_v1.py` | 6,725 bytes / 132 lines; SHA-256 `b86441be8e146ac430dd684d6c8e5a2cc1bf7d292a9b879398757a268088c28a` | Shared bounded Git/Docker process and receipt helpers. |

### Import and startup blockers

- `server.py` registers `homelab_ai_dev` unconditionally. Importing the module executes top-level imports of `homelab_ai_dev_stage2`, `homelab_ai_dev_stage3` and `homelab_scoped_router_candidate`; it then reads `ROOT/evidence/qualification-v2.json` and `ROOT/evidence/qualification-v3.json` to decide whether to install role wrappers. These are not lazy imports or per-call checks.
- The module hard-codes `ROOT=/home/core/.local/share/homelab-ai-dev` and `PROJECTS=/olympus/hermes-data/projects`. It expects a pre-existing releases tree for Beads, OpenSpec, Codebase Memory and Superpowers, plus qualification evidence and project state under that external root. A clean friend install does not provide these paths. The selected `source/runtime` tree has no `evidence/` directory. Importing this registrar unchanged into a clean MCP Lab container is therefore not portable and can fail before the MCP server starts.
- `homelab_resources_v1.container_capture` invokes the host Docker CLI at `/usr/bin/docker`; stage 3 also inspects and runs a pinned scanner image through Docker. The MCP Lab core intentionally has neither Docker CLI nor `/var/run/docker.sock`. The developer pack cannot function in the default container without a separate host-side integration.
- The single public `lab_ai_dev` tool multiplexes many task, specification, Git, source-index, audit and engineering-workflow actions through generic `action/project/value/other` arguments. This keeps the catalogue compact but produces a very broad, weakly typed action surface. Preserve the existing contract during source admission; for a new product API, consider typed subgroups only after exact 41/42-tool parity is recorded.

### Reuse and simplification

- The module depends on real, already available tools: Beads (`bd`), OpenSpec, Codebase Memory and Git. The project research already prefers the established Beads/OpenSpec/Codebase Memory tools and the official GitHub MCP server where contracts match. Avoid rewriting those systems or duplicating GitHub API coverage.
- Keep only the thin local adapter functions that enforce project identity, scoped paths, compare-and-swap writes, evidence receipts and policy. Move these into a small portable project-workflow core with explicit per-install roots and readiness checks.
- Load stage 2/3 only when the developer-workflow pack is explicitly enabled; do not import a 300+ KB toolchain and read external qualification files merely to start the default MCP server. The pack must fail closed with `NEEDS_CONFIG` / `NEEDS_HOST_HELPER` rather than crashing server startup.
- The module's `get_project` is imported by artifact quarantine, and `tracked_project_write` is imported by the privileged admin adapter. Those consumers should depend on a small project identity/authorization interface, not the full developer workflow registrar.
- `homelab_archive_custody.py` is present under `source/candidates`, not `source/runtime`; `homelab_ai_dev._native_archive_binding` imports it only inside the function. Archive actions therefore require a separately admitted candidate dependency and must not be advertised as READY in the default profile.
- No source file was deleted. This pack is an optional developer/maintainer capability, not a core runtime dependency. Preserve its scoped Git and workflow receipts until a tested replacement is accepted.



## Focused review: desktop diagnostics, remote filesystem, SSHFS and VPN backup (2026-12-04)

| Module | Observed identity | Surface and boundary |
|---|---|---|
| `homelab_desktop_diagnostics.py` | 10,563 bytes / 194 lines; SHA-256 `aaf3d9bcc27032101268e9dd5e03456ee75fff557b51e7c9bce40ca54219563b` | One read-only desktop diagnostics tool; RAM, PSS/SwapPss, slab, Shmem/tmpfs, ZRAM and NVIDIA GPU. |
| `homelab_extended.py` | 6,330 bytes / 119 lines; SHA-256 `79c4ae59ba7f373f0753374d372a673a4351b0e0a7efbd9e20e5f3ca9b5399b0` | Thirteen remote file/Git/Docker tools over the general filesystem worker. |
| `homelab_sshfs_recovery.py` | 2,946 bytes / 69 lines; SHA-256 `42c40b0cd0272602149733f98cf8787401911f4f0d7b16c720770c1b00160614` | One fixed-action SSHFS inspect/recover tool. |
| `homelab_vpn_backup_v1.py` | 15,047 bytes / 331 lines; SHA-256 `8053805ad6e1cd964819c23befa6833697e9282f7163385eb77b7e8f5870753a` | Fixed OpenWrt backup/status/verification tool; no restore or flash action. |

- Desktop diagnostics uses a fixed SSH destination `admin@192.168.2.50`, strict host-key checking, batch mode, no sudo and no caller-supplied path/command. It Base64-encodes and sends its complete embedded 10 KB collector script on each request, with a 35-second timeout and 180 KB response cap. The measurements are useful and read-only, but the fixed desktop and repeated code transfer make this an optional desktop pack, not a portable core service. Prefer one reviewed, hash-pinned installed collector at a fixed remote path; retain strict SSH verification and benchmark before adding connection multiplexing.
- `homelab_extended.invoke` runs the worker locally on mini-PC, but Base64-transfers the complete `homelab_worker.py` to the fixed desktop IP on every desktop request. It exposes list/read/write/replace/search, Git status/diff, Python syntax, Docker ps/stats/logs and an explicitly confirmed Docker restart. The restart is mutating and can cause downtime. Keep read-only and mutating actions separately authorized; do not expose this as a generic shell or Docker socket.
- The write and replace handlers lazily import `tracked_project_write` from the 220 KB `homelab_ai_dev` module. This means simple remote file writes depend on the full owner-specific developer workflow and its external evidence/release state. Extract a small project receipt/CAS helper with configured roots; do not import the whole AI-dev pack just to record a file change.
- SSHFS recovery targets only `/home/admin/project` through the fixed helper `/home/admin/.local/share/minipc-sshfs/mj_sshfs_recover.py`. It allows inspect or a separately confirmed recovery action, with no sudo, arbitrary mount path, user or service. It is an owner-specific operational helper and should be a separately enrolled host pack.
- VPN backup uses a fixed SSH operation allowlist and private state. It validates archive/member paths, digests and size limits, uses `O_NOFOLLOW`/locks, streams tar over SSH and includes negative self-tests. The public action can create and verify backups but does not restore, flash or reboot. Keep it as a separate router-backup capability; do not replace it with a generic tar/SSH command.
- These adapters have different privilege and lifecycle boundaries. Share a small validated SSH transport only if it preserves per-host identity, host-key pinning, operation allowlists, deadlines and audit. Do not combine desktop diagnostics, filesystem writes, SSHFS recovery and router backup into one universal worker.

## Cleanup audit: retired FCC temporary runner (2026-12-04)

- `runtime/homelab_fcc_temporary.py` is 5,409 bytes / 117 lines, SHA-256 `9979ae9d4c59f6c49a6d31357d7346a35cc57e11d9925f436812735a472288a5`. It defines a four-hour owner-only lease and three temporary FCC script-runner tools, but a read-only search across 256 source files found no import references.
- The deployment script explicitly lists it in `EXCLUDE_DEPLOY`; its comment records that `server.py` registers no FCC tool and that the temporary lease was retired in the 2026-11-28 work log. The MCP Lab selector already lists it in `EXCLUDED`, and `docs/migration.md` records one excluded temporary module.
- The historical `SOURCE_MANIFEST.active_server_import_order` still mentions it, but the deployment script explicitly marks that inventory entry stale. The active deployment selector and actual import graph take precedence.
- **Disposition:** keep the source copy for provenance until the source owner archives it; keep it excluded from the MCP Lab candidate/runtime and the 41/42-tool catalogue. No source deletion is needed. This is the one confirmed unshipped/unused runtime file; other unregistered Python files are entrypoints or helper modules with import edges and are not deletion candidates on filename alone.



## Focused review: hardware, MIDI, project runners and VPN cleanup (2026-12-04)

Read-only review of the remaining owner-specific hardware, audio, project-runner and VPN cleanup modules. No tool was executed; no Home Lab source, service, router or project state was changed.

| Module | Observed identity | Surface / boundary |
|---|---|---|
| homelab_tyan_airi.py | 18,896 bytes / 280 lines; SHA-256 f3a08759704d1bed93d1adb28e79ca8f1bd7c0028e30960c57fcd10586a98dda | Tyan AIRI build/deploy/smoke and native-browser fixture actions. |
| homelab_llmd_v107.py | 2,865 bytes / 50 lines; SHA-256 fe6beb72a87ea9305f8f8019ac244e9093288c55f8fc7a7a8467478ff6431220 | Owner-enrolled remote LLM Discovery job runner. |
| homelab_vpn_project_cleanup.py | 4,212 bytes / 48 lines; SHA-256 ccd38b202069b73d1d05d6d627c469a74f1c0bb49fa8e9afed4f3f5f80a001fa | VPN-only archival and backup-relocation wrapper. |
| homelab_midi_workflow_v3.py | 5,977 bytes / 131 lines; SHA-256 5f6eb1a91ee504b72992d7132cde4740f3f99b883e026c975d88e4a8b02eb655 | Fixed GigaAM canary install/inspect/rollback and ARMHF build. |
| homelab_midi_offline_workbench.py | 4,372 bytes / 86 lines; SHA-256 38496edcfb83a1ff0de402a480637d2f141ccd813f2a5386bb9eb4fe8f9ee927 | SHA-pinned remote MIDI script runner with mandatory bubblewrap isolation. |
| homelab_midi_dev_v2.py | 3,492 bytes / 69 lines; SHA-256 fd8403b21ca8f6e5287b8faac1f7a1b56b48376a39bd5f50722255e194aa4209 | Fixed MIDI development actions; local credential-broker request and pinned remote offline script. |
| homelab_midi_password_broker.py | 1,269 bytes / 25 lines; SHA-256 b4d58d6448ab1060b96cc94f7653481c8165a4d7001c9af2ea12fd6f0ee383b0 | Thin UNIX-socket client for a separately installed local credential broker. |
| homelab_myjustice_v66.py | 2,960 bytes / 61 lines; SHA-256 f1462a709a48f9eaa6ec0f7421c5bf694f1d3b1654ac30f99bb3c9068c1e4262 | Fixed versioned My Justice staging runner. |
| homelab_myjustice_v67.py | 2,970 bytes / 61 lines; SHA-256 75af820dfc0435cd4fd6b7bcdab87b679a9dfafcce29e3ca22cd3d6b9a2675b5 | Fixed versioned My Justice staging runner. |
| homelab_myjustice_v68.py | 2,986 bytes / 61 lines; SHA-256 a1411535346ed9791f646485514c2e5c6c062159a3e0aee54edfe320d0e56502 | Fixed versioned My Justice post-restart staging runner. |

### Portability and privilege boundaries

- Tyan AIRI is not a generic Docker tool. It assumes the /olympus Compose project, a fixed source/staging tree, a fixed service/image and a mini-PC HTTP endpoint. build_start and deploy require exact confirmations; deploy recreates only the named service with docker compose up -d --no-deps --no-build --force-recreate. It also uses homelab_resources_v1.heavy_job for the native-browser fixture. Keep it as an optional hardware/AI pack with per-install paths, endpoint and service allowlists; do not grant the default MCP container Docker access.
- LLMD is explicitly not a sandbox: the remote helper runs as desktop admin with Docker access. It has an owner-enrollment marker, a fixed remote script directory, SHA-256 checks, one-job-at-a-time behavior and a 900-second timeout, but an already running job is not cancelled when enrollment is revoked. This is a separate high-privilege maintainer pack, not a friend-facing default capability.
- The VPN cleanup wrapper accepts only fixed inspect/apply operations and exact confirmation strings. It pins two helpers in the private state tree, including a separate backup-relocation worker. That worker implementation is outside the reviewed runtime source; the wrapper's docstring says an external verified archive precedes removal, but the worker's behavior has not been independently reviewed here. Keep the pack disabled until both helper files, their hashes, archive verification and recovery behavior are admitted and tested.
- MIDI workflow actions are fixed enums, not arbitrary shell or SSH. Install/rollback changes a canary installation; ARMHF build uses a fixed remote operation. Keep this as an optional hardware/audio pack with explicit per-install enrollment and a documented rollback.
- The MIDI offline workbench requires bubblewrap and fails closed if it is unavailable; its remote runner is SHA-pinned and its execution profile hides network, home and devices. This is a useful isolation pattern to reuse for future user-supplied offline checks, not a reason to add another generic execution service.
- The MIDI development adapter talks to a local UNIX credential broker; the MCP tool receives status rather than credential material. Keep the broker separately installed and permissioned; do not move its secrets into Compose environment or the MCP process.
- The three My Justice adapters are structurally the same 61-line flow: fixed SSH target, fixed per-version bridge path, SHA-256 pin, strict action enum and version-specific confirmation. Keep three public names and independent bridge digests, but factor the repeated internal pinned-SSH invocation into one helper after exact source admission. This reduces duplicated transport code without changing the 41/42-tool public contract.
- The v6.8 tool description says RUN MY JUSTICE V68 STAGING, but its actual VALID["run"] value is RUN MY JUSTICE V68 POSTRESTART. The implementation accepts only the latter. Correct the description or add a contract test before importing; never broaden the accepted confirmation string to hide the mismatch.

### Product disposition and cleanup

- Keep Tyan AIRI, LLMD, VPN cleanup, MIDI and My Justice out of the default portable core. They depend on hardware, owner-specific projects, remote hosts, elevated privileges or external helper files. Model them as separately enrolled optional packs with validated per-install configuration and readiness checks.
- No additional deletion candidate was established. These modules are registered or have explicit dependency edges; their versioned paths, hashes and confirmation strings are part of the current behavior. Consolidate only the repeated My Justice transport helper after the source snapshot and tool catalogue are admitted.
- Preserve the retired FCC temporary runner exclusion already recorded above. It remains the only confirmed unshipped/unused runtime module in this review; retain its source for provenance rather than deleting it from the Home Lab checkout.
- The default product should expose no arbitrary remote Python, general SSH, router root, Docker daemon or host-admin capability. Optional packs must not be imported merely because their source files exist; disabled packs should report NEEDS_CONFIG or NEEDS_HOST_HELPER without preventing core startup.
