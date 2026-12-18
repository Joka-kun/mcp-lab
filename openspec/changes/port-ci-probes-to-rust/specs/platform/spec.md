## ADDED Requirements

### Requirement: Rust qualification probes
Shared CI SHALL exercise the exact selected Core binary without requiring Python for the MCP matrix or native Beads qualification.

#### Scenario: Catalog qualification
- **WHEN** the matrix runs
- **THEN** every tool in each profile receives both argument probes and any contract or state mismatch fails the check

#### Scenario: Native task recovery
- **WHEN** the native owner is interrupted during a task update
- **THEN** a fresh owner and the pinned Beads CLI agree on the task and its recoverable lease
