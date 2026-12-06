# ADR 0009: Adopt the four native Developer Ecosystem foundations

- **Status:** Superseded by [ADR 0024](0024-task-and-execution-state-ownership.md)
- **Date:** 2026-12-05
- **Task authority:** [GitHub coordination decision](https://github.com/Joka-kun/mcp-lab/issues/148)

## Decision

The Developer profile integrates upstream tools through their native interfaces. GitHub Issues owns MCP Lab work items and dependencies.

- Beads remains a version-pinned compatibility candidate for isolated fixtures.
- OpenSpec owns requirements, change proposals, design, validation and archive.
- Codebase Memory owns repository indexing, graph queries and coverage.
- Superpowers owns agent-side engineering skills and methodology.

MCP Lab owns only installation, configuration, access boundaries, lifecycle, diagnostics and end-to-end acceptance. Use native interfaces and preserve upstream data ownership. Do not build parallel task, specification, graph or skills systems.

Beads embedded Dolt remains the default single-writer mode. Server mode is an opt-in only after measured concurrent-writer demand. Codebase Memory evidence is trusted only after a successful index for the exact Git revision and coverage verification.

The pinned asset manifest records upstream source, license, versions, digests and qualification evidence. Verify artifact identity and supported architectures, exercise the native workflow and recovery, and qualify a release before activation.
