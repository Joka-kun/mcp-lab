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