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

## Follow-up evidence from deployed code (2026-12-04)

- Read-only listing of the deployed runtime found 56 Python modules. The deployed `server.py` is 504 lines and its SHA-256 matches the pinned server checkpoint. Its annotated literal `REGISTRATIONS` table contains 38 ordered entries, dynamically imported using `import_module`; direct import scans alone would miss these edges.
- Fully read three 61-line versioned project-test adapters (entries 11–13). Their SSH/hash-check/JSON-result and action validation logic is nearly identical; keep version-specific pinned digests, explicit confirmations, tool names, timeouts and behavior. One adapter's documentation says STAGING while its actual run confirmation says POSTRESTART. Reconcile documentation and behavior explicitly after source admission; never relax confirmation. Consolidate only in an admitted copy, with negative authorization and schema/behavior parity tests.
- Reviewed the full 149-line Compose adapter and 133-line developer-runtime indirection module, plus the first 300 of 388 worker lines. Compose has a fixed default project path and subprocess operations; the indirection module lazily imports the primary runtime. Neither can be deleted solely from the registrar table. Preserve worker path guards and atomic writes.
- Canonical source root was outside the connector's approved read scope; no attempt to bypass it. Deployed runtime evidence is not a substitute for source selector parity. No source was copied or production modified.
