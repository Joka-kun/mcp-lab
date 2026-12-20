## ADDED Requirements

### Requirement: Live Codebase Memory layout

MCP Lab SHALL resolve the pinned Codebase Memory artifact in the live Core installation and keep managed graph state and revision receipts under the private state root.

#### Scenario: Isolated live Core

- **WHEN** a registered clean workspace is indexed from the live Core without a product checkout
- **THEN** the adapter uses the verified installed binary and private state paths
- **AND** it publishes a receipt only after exact-HEAD, clean-tree and requested coverage checks succeed

#### Scenario: Unverified index

- **WHEN** the artifact, receipt, revision or requested coverage cannot be verified
- **THEN** the adapter reports the index as unavailable or stale and does not use it as current graph evidence

### Requirement: Native component qualification evidence

MCP Lab SHALL distinguish installed candidate artifacts from qualified components and bind qualification evidence to the pinned version, artifact identity and tested platform.

#### Scenario: Native workflow passes

- **WHEN** a pinned component passes its required native workflow in disposable state
- **THEN** the manifest records the reproducible evidence and only marks the component qualified when all required checks are complete

#### Scenario: Incomplete qualification

- **WHEN** a required native check or agent-side skill verification is missing
- **THEN** the component remains pending or partial and the profile does not report qualified
