# Verification

Base `76282710`. The catalog, worker admission and operator delivery guard are covered by `tests/test_server.py` and `tests/test_dev_workflow.py`. Linux tests exercise fixed argv, bounds and exclusion of kernel addresses. Native OpenSpec validation passed.

A disposable workspace with native Beads 1.3.4 successfully ran task `fixture-8c4` through the canonical MCP server and Unix Host Execution Broker. Run `99b9cdc746e84de9b50c6dfc4acb4c9f` tested and separately reviewed tree `8b34ddaba4c8f45c22080dc656dec9cacbfa97e4` in real isolated Docker workers. The preview contained the same tree and patch, with SHA-256 `9b21996215d8b29d92525cd6fe6e3203ea57082981d776ff13a97324de64b73e`. The source checkout and its HEAD were unchanged. The worker digest was `sha256:46aa2c4362af1bb2fb351ed6a85a34ae8fc558069f95105fe39ad8ff765470bd`. The fixture made no GitHub write.

On Olympus, the candidate Linux adapter ran through a granted target and the audited plan/execution API in a disposable networkless Core container. Host and Core both observed `/proc/modules`. The hosted connection and production worker remain separate acceptance items.

Core `ab153896` was deployed on Olympus with tested image rollback and verified state backup `/var/lib/mcp-lab/.state/upgrade-backup-20261210T151554750694499Z`. The existing private tunnel restarted on the unified command after backing up its configuration. That exact stdio command returned 32 tools, v7, 12 workspaces, the four real Beads tasks and the committed MCP Lab README. The granted `Olympus kernel` target listed 125 modules without truncation. Refresh and verification inside ChatGPT are separate from stdio verification. The live image currently has no configured production workflow worker, delivery destination or Docker SSH context.

The full local suite ran 629 tests with the pinned Beads executable and Docker enabled. 628 passed and one was skipped. The staged Gitleaks scan reported no findings.

After the hosted call exposed a label mismatch, Core `b92158b0` was deployed with backup `/var/lib/mcp-lab/.state/upgrade-backup-20261210T152237811100939Z`. The workspace name now matches project `MCP_Lab`. Workspace ID `16b8e4a9-a0cf-408b-ab0c-1d23ee083762` and its path were preserved. The deployed stdio command accepted `workspace_id=MCP_Lab` and `path=README.md`, returned committed file content, and still returned four Beads tasks and all 125 module records. The 16 focused server and workflow tests passed after the change.

Hosted ChatGPT then confirmed that the same named-workspace call returned the complete README at revision `09daf7afce8f1c85791bc2b8e1960d010181a5912e62bfb8ccdb47fe0371bb66`. The eleven attached project labels match their workspace names. This verifies the hosted file read. The live patch-to-review path and draft publication remain open.
