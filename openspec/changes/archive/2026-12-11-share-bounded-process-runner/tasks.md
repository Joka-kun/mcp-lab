## 1. Shared process supervisor

- [x] Add a private bounded runner with fixed argv, explicit cwd/environment, concurrent pipe draining, finite deadlines and output budgets.
- [x] Route Codebase Memory operations through the shared runner without changing adapter-specific policy or error semantics.
- [x] Add direct tests for output capture, exit status, output caps, invalid input and descendant cleanup.
- [x] Run the full unit/MCP suite and strict OpenSpec validation on the rebased branch. Verified on the deployment host (x86-64 Ubuntu, uv 0.10.0, Python 3.12) at head `5d903ad0`, which contains this change: 274 passed plus 71 subtests, and strict OpenSpec validation OK for all 5 active changes and all 6 main specs.
- [x] Obtain successful hosted CI and Secret Scan results for the exact branch head.
