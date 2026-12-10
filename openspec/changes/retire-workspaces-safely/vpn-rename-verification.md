# VPN workspace rename verification

Date 2026-12-10. Base source `116ad79d`, initial runtime `cc7e6a0c`.

- The live SQLite rename updated labels only from VPN/Tachyon to VPN. Workspace `037ebb3e-6343-403b-b028-a7cb409362c8`, project `53be5c44-6166-4a33-8d31-99c954e9dcb9`, source path `/olympus/hermes-data/projects/VPN`, and all 697 workflow records were preserved.
- Verified backup before the rename: `/var/lib/mcp-lab/.state/vpn-rename-20261210T124833Z`.
- Native OpenSpec strict validation passed before the code edit. The focused state, CLI, project and MCP tests passed 89 cases. A disposable CLI fixture confirmed rename and idempotent retry.
- The authenticated Codex MCP connection `mcp_lab_projects` now selects the full profile using its fixed SSH launch command.
