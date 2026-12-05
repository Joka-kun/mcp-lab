## 1. Shared process boundary

- [x] Add the shared bounded process runner with fixed argv, explicit cwd/environment, concurrent stream draining, deadline and process-group cleanup.
- [x] Preserve Codebase Memory's per-stream output limit and OpenSpec's aggregate output limit.
- [x] Replace duplicated low-level runners while retaining adapter-specific error/exit behavior.
- [x] Add direct tests for stream capture, output budgets, invalid command strings, timeout and descendant cleanup.
- [ ] Run strict OpenSpec validation and the complete CI suite on the rebased branch.
- [x] Add an AST-based architecture fitness test that prevents native process supervision from being duplicated outside mcp_lab.process.
- [x] Fail clearly before process creation on non-POSIX platforms; keep Windows Job Object support explicitly out of scope until implemented and tested.
