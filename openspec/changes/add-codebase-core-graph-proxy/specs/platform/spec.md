## ADDED Requirements

### Requirement: Agent-facing Codebase Memory access is mediated by MCP Core

MCP Lab MUST expose graph access only through narrow Core tools bound to an explicitly registered workspace ID. It MUST NOT expose the upstream Codebase Memory server or maintenance profile directly to agents.

#### Scenario: Unregistered workspace

- **WHEN** an agent requests graph evidence for a workspace ID that is not registered
- **THEN** MCP Lab rejects the request before invoking Codebase Memory

#### Scenario: Stale or unverifiable checkout

- **WHEN** the workspace receipt is missing, malformed, dirty, or mismatches the canonical root, Git HEAD, installed component version, artifact digest or binary digest
- **THEN** MCP Lab rejects the graph request before invoking a graph query
- **AND** no graph evidence is returned

### Requirement: Graph results are source-path verified before exposure

MCP Lab MUST verify every source path represented in a non-empty graph search, trace or snippet response against both the MCP Lab receipt and Codebase Memory's current coverage metadata before returning the response.

#### Scenario: Fresh graph evidence

- **WHEN** all result paths are recorded in the receipt and upstream coverage reports matching generation, complete hash records, `no_recorded_issue` and `metadata_match`
- **THEN** MCP Lab returns the graph result with its exact Git SHA and verified path list

#### Scenario: Unrecorded, stale or unknown source path

- **WHEN** any result path is absent from the receipt, outside the registered workspace, malformed, or does not pass upstream coverage
- **THEN** MCP Lab rejects the entire graph response
- **AND** no partial result is exposed

#### Scenario: Non-empty result without source identity

- **WHEN** a graph query returns evidence but MCP Lab cannot extract its source file paths
- **THEN** MCP Lab rejects the response

#### Scenario: Empty graph result

- **WHEN** the upstream graph query returns an explicitly empty result
- **THEN** MCP Lab may return the empty result with an empty verified-path list

### Requirement: Exact-file outline is scoped before the read

MCP Lab MUST validate and verify the requested relative file path before calling the upstream file-outline tool.

#### Scenario: File outline

- **WHEN** an agent requests an outline for a file with fresh receipt and upstream coverage
- **THEN** MCP Lab reads only that exact file path
- **AND** returns the Git SHA and verified path

- **WHEN** the requested path is absolute, traverses outside the workspace, is missing or is not covered
- **THEN** MCP Lab rejects the request before the upstream outline call

### Requirement: Agent-facing upstream calls use the read-only scout profile

MCP Lab MUST use a fixed allowlist and the upstream `scout` profile for graph search, trace, snippet, outline and coverage checks. Indexing and maintenance MUST remain outside the agent-facing tool surface.

#### Scenario: Unsupported tool

- **WHEN** a caller attempts to select an upstream maintenance or arbitrary tool name
- **THEN** MCP Lab rejects the operation

### Requirement: Coverage verification is bounded and batched

MCP Lab MUST verify up to 128 exact paths in one coverage request rather than spawning one subprocess per path.

#### Scenario: Multi-file graph result

- **WHEN** a graph response contains multiple distinct source paths
- **THEN** MCP Lab verifies them in one coverage call
- **AND** rejects the entire response if any path is missing or stale

- **WHEN** a request contains more than 128 paths
- **THEN** MCP Lab rejects it before starting the coverage subprocess
