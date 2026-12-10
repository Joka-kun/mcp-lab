# Verification

Base `76282710`. The catalog, worker admission and operator delivery guard are covered by `tests/test_server.py` and `tests/test_mcp_workflow.py`. Linux tests exercise fixed argv, bounds and exclusion of kernel addresses. Native OpenSpec validation passed.

A disposable workspace with native Beads 1.3.4 successfully ran task `fixture-8c4` through the canonical MCP server and Unix Host Execution Broker. Run `99b9cdc746e84de9b50c6dfc4acb4c9f` tested and separately reviewed tree `8b34ddaba4c8f45c22080dc656dec9cacbfa97e4` in real isolated Docker workers. The preview contained the same tree and patch, with SHA-256 `9b21996215d8b29d92525cd6fe6e3203ea57082981d776ff13a97324de64b73e`. The source checkout and its HEAD were unchanged. The worker digest was `sha256:46aa2c4362af1bb2fb351ed6a85a34ae8fc558069f95105fe39ad8ff765470bd`. The fixture made no GitHub write.

On Olympus, the candidate Linux adapter ran through a granted target and the audited plan/execution API in a disposable networkless Core container. Host and Core both observed `/proc/modules`. The hosted connection and production worker remain separate acceptance items.
