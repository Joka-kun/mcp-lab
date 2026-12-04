# Current tool capability inventory

**Status:** preliminary, read-only review  
**Source:** canonical Home Lab MCP server snapshot, 2026-12-04  
**Purpose:** plan a portable MCP Lab product without shipping the developer's host configuration.

The canonical server declares 38 ordered registrar entries. This is not the same as the live MCP tool count: the accepted smoke surface is 41 tools by default and 42 when the optional artifact project is enrolled.

This document is an initial portability map, not a complete security audit. It was produced from the complete server.py, the registration/group map, and bounded first-pass reads of all 38 registrar modules. Large modules still need full-file review. No source was copied or modified during this inventory.

## Public grouped interfaces

The current server groups underlying tools into stable public operations. The exact tool schemas must be captured by the read-only MCP verifier after the source snapshot is admitted.

| Public group | Operations |
|---|---|
| lab_host_health | mini, desktop_ssh, desktop |
| lab_files_query | list, search, python_syntax |
| lab_admin_query | capabilities, list, metadata |
| lab_git | status, log, diff |
| lab_docker_read | ps, stats, logs |
| lab_compose_read | validate, ps, port |
| lab_artifact | capabilities, upload_chunk, status, finalize |
| lab_vps_probe | desktop_route, router_wan |
| lab_myjustice_environment | v66, v67, v68, preview |
| lab_midi_ops | npu, dev, workflow_v3, trace_v4, prefix_v5, vqe |
| lab_vpn_diagnostics | router_read, google, release |
| lab_olympus_inspect | runtime, harness, native_probe, diagnostics, tpm |
| lab_host_maintenance | fix_hermes_permissions, remove_torrserver, retire_verified_index_generations |

## Registrar inventory

The pack names below are provisional categories based on module purpose. They must be confirmed by full-file review and exact tool-catalogue capture.

| Registrar module | Provisional pack | First-pass portability/security signals | Required treatment |
|---|---|---|---|
| homelab_extended | host/network | Hardcoded endpoint and SSH use | Move targets to per-install config; test SSH trust. |
| homelab_maintenance | host maintenance | Fixed /opt configuration path; subprocess operations | Optional host pack; explicit allowlist and path policy. |
| homelab_admin | privileged host | Calls sudo against a root-owned allowlisted helper | Separate minimal host helper; never sudo inside core container. |
| homelab_compose | container operations | Compose subprocess logic; no personal endpoint found in sampled range | Candidate for generic core after full path/permission review. |
| homelab_vps_route | network/VPS | Fixed address and SSH | Per-operator target and SSH identity config. |
| homelab_vps_router_wan | network/router | Multiple fixed addresses and SSH | Per-operator router/VPS config and credentials. |
| homelab_myjustice_commands | MyJustice domain | Fixed staging/consolidation/lock paths; subprocess | Optional domain pack; project-local state/config. |
| homelab_artifact_tools | artifacts/projects | Project identity, file-origin and state requirements | Optional pack; per-install project registry and storage roots. |
| homelab_tyan_airi | Tyan/AIRI domain | Fixed test-input and working directories; subprocess | Optional pack; validate software and paths. |
| homelab_sshfs_recovery | remote desktop | Fixed desktop endpoint, helper path and helper hash | Optional pack; operator-provided SSH target and pinned helper. |
| homelab_myjustice_v66 | MyJustice domain | Fixed endpoint/path and SSH | Optional pack; parameterize target and project root. |
| homelab_myjustice_v67 | MyJustice domain | Fixed endpoint/path and SSH | Optional pack; parameterize target and project root. |
| homelab_myjustice_v68 | MyJustice domain | Fixed endpoint/path and SSH | Optional pack; parameterize target and project root. |
| homelab_myjustice_preview | MyJustice domain | Multiple endpoint/path references and subprocess | Optional pack; review preview safety and write scope. |
| homelab_olympus_release | Olympus domain | Fixed deployment input path | Optional pack; operator-defined project root and release policy. |
| homelab_midi_password_broker | MIDI/secrets | Fixed state path | Optional pack; use project-local secret storage. |
| homelab_midi_dev_v2 | MIDI/NPU | Fixed paths and SSH | Optional pack; parameterize host and workspace. |
| homelab_midi_workflow_v3 | MIDI/NPU | Multiple addresses/paths, SSH and privileged operations | Optional pack; isolate host actions and credentials. |
| homelab_midi_trace_v4 | MIDI/NPU | Fixed state path | Optional pack; project-local state. |
| homelab_midi_prefix_v5 | MIDI/NPU | Fixed state path | Optional pack; project-local state. |
| homelab_midi_offline_workbench | MIDI/NPU | Fixed paths and SSH | Optional pack; local/remote workspace configuration. |
| homelab_midi_release_v1 | MIDI/NPU | Fixed state path | Optional pack; project-local state and release policy. |
| homelab_midi_vqe_v468 | MIDI/NPU | Fixed state path | Optional pack; project-local state. |
| homelab_midi_project_root_v480 | MIDI/NPU | Fixed project-root assumptions and privileged operation | Optional pack; explicit project root and host helper. |
| homelab_vpn_router_read | VPN/router | Fixed router addresses and SSH | Optional pack; operator-supplied router endpoint and auth. |
| homelab_vpn_router_ops_v2 | VPN/router | Fixed router API address and direct network calls | Optional pack; per-install endpoint/token and strict operation allowlist. |
| homelab_myjustice_sources_v1 | MyJustice domain | Project path assumptions and subprocess | Optional pack; project-local configuration. |
| homelab_olympus_test_v1 | Olympus domain | Fixed paths, SSH and privileged operations | Optional pack; separate host capability boundary. |
| homelab_olympus_transport_v2 | Olympus domain | Fixed paths and subprocess | Optional pack; project-local config. |
| homelab_olympus_native_probe_r51 | Olympus domain | Fixed paths and subprocess | Optional pack; validate target hardware and paths. |
| homelab_olympus_r76 | Olympus domain | Fixed path and subprocess | Optional pack; configurable workspace. |
| homelab_olympus_tpm_read | hardware/TPM | Fixed sudo TPM inventory helper | Optional host helper; read-only and hardware-specific. |
| homelab_olympus_host_access | privileged host | Owner-enrolled host script runner with Docker access; explicitly not a sandbox | Do not enable by default; redesign as fixed allowlisted operations or keep unsupported. |
| homelab_vpn_project_cleanup | VPN/project archive | Fixed owner-enrolled state and pinned workers | Optional pack; project-local state, explicit archive/restore tests. |
| homelab_llmd_v107 | LLM daemon | Fixed endpoint/path and SSH | Optional pack; operator-defined endpoint and auth. |
| homelab_ai_dev | developer workflow/control plane | 3,113 lines; directly invokes Docker via /var/run/docker.sock | Separate developer-operations pack; never mount Docker socket into core. |
| homelab_desktop_diagnostics | desktop operations | Fixed desktop address, SSH and privileged operations | Optional pack; operator-provided host identity and narrow helper. |
| homelab_vpn_backup_v1 | VPN backup | Fixed path and SSH assumptions | Optional pack; configurable backup root and restore qualification. |

## Initial pack proposal

1. **Core:** protocol server, safe health/read-only diagnostics, project-local files and Git where path policy is proven.
2. **Container operations:** Compose validation/status and read-only Docker inventory; mutating Docker operations require a separate privilege decision.
3. **Network infrastructure:** router, VPN, VPS, SSH and desktop operations with operator-supplied endpoints and credentials.
4. **Artifacts/projects:** project identities, file references, artifact upload and quarantine with per-install storage.
5. **Domain packs:** MyJustice, MIDI/NPU, Tyan/Olympus and LLM-specific workflows.
6. **Developer workflow:** Beads, OpenSpec, Codebase Memory, GitHub and Home Lab development operations.

A full profile may install all packs, but tools must report READY, NEEDS_CONFIG, NEEDS_CREDENTIALS, NEEDS_HOST_HELPER or UNSUPPORTED. A tool must never silently use the developer's personal endpoints or project paths.

## Hard security boundary

The current source contains multiple privilege models:

- root-owned allowlisted helper invoked through sudo;
- fixed sudo TPM inventory;
- owner-enrolled host script execution as the core user with Docker access;
- direct Docker socket use by the Home Lab developer control plane.

These must not be collapsed into a broad privileged container. Each enabled host capability needs an explicit principal, named operation allowlist, argument/path validation, timeout/output bounds, audit record and negative authorization tests. Otherwise it remains disabled.

## Next review steps

- [ ] Read every selected registrar module in full, including all remaining pages of long modules.
- [ ] Capture exact 41/42 MCP tools/list catalogue and bind it to the admitted source manifest.
- [ ] Map every public tool to its implementation, module, capability, pack, dependencies, environment variables, paths, credentials and read/write/privileged behavior.
- [ ] Identify dead, superseded or duplicate modules only after confirming registrar and indirect-import consumers.
- [ ] Decide which domain packs are generic enough to ship and which remain optional.
- [ ] Parameterize personal values in the MCP Lab copy only, after exact source admission.
