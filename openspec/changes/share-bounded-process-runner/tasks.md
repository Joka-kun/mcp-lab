## 1. Shared process supervisor

- [ ] Add a private bounded runner with fixed argv, explicit cwd/environment, concurrent pipe draining, finite deadlines and output budgets.
- [ ] Route Codebase Memory operations through the shared runner without changing adapter-specific policy or error semantics.
- [ ] Add direct tests for output capture, exit status, output caps, invalid input and descendant cleanup.
- [ ] Run the full unit/MCP suite and strict OpenSpec validation on the rebased branch.
- [ ] Obtain successful hosted CI and Secret Scan results for the exact branch head.
