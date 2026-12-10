# VPN workspace rename verification

Date 2026-12-10. Base source `116ad79d`, initial runtime `cc7e6a0c`.

- The live SQLite rename updated labels only from VPN/Tachyon to VPN. Workspace `037ebb3e-6343-403b-b028-a7cb409362c8`, project `53be5c44-6166-4a33-8d31-99c954e9dcb9`, source path `/olympus/hermes-data/projects/VPN`, and all 697 workflow records were preserved.
- Verified backup before the rename: `/var/lib/mcp-lab/.state/vpn-rename-20261210T124833Z`.
- Native OpenSpec strict validation passed before the code edit. The focused state, CLI, project and MCP tests passed 89 cases. A disposable CLI fixture confirmed rename and idempotent retry.
- The authenticated Codex MCP connection `mcp_lab_projects` now selects the full profile using its fixed SSH launch command.
- Core-only rollout from `8579a9e2` installed image `sha256:8fed795bea344d92e4b40ebcd2e5c514b10fd37364dfe4acc2be55015f889ee7` after passing the offline upgrade and rollback rehearsal. The broker remained active. Verified update backup `/var/lib/mcp-lab/.state/upgrade-backup-20261210T125148254833640Z`; previous image retained as `mcp-lab:rollback`.
- An SDK client used the saved Codex command over SSH and verified 30 full-mode tools, including workspace rename, registration and removal, workflow controls and typed infrastructure operations. The two narrower profiles retained their 16 and 17 tools. The live rename retry returned the existing VPN workspace, project discovery returned the same project ID, and the registry was ready.
- Exact-build Docker suite: 625 tests discovered, 623 passed and 2 skipped. The continuous coordinator and 12 isolation checks passed.
