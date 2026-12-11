## ADDED Requirements

### Requirement: Unified MCP source-to-review
The canonical MCP server SHALL advertise the same tool catalog for all connections and enforce authorization at invocation. File reads and workflow mutations SHALL identify a registered workspace. The server SHALL use an operator-pinned worker image, check and in-image reviewer. Candidate patches SHALL be bounded to 2 MiB and applied only in an isolated checkout. Publication SHALL require an explicit operator approval and support an exact reviewed-tree precondition.

#### Scenario: Candidate submission
- **WHEN** the current owner submits an inline patch to a run created by the MCP workflow
- **THEN** the existing broker verifies it in an isolated checkout and the trusted reviewer reviews the exact verified tree.

#### Scenario: Unregistered workspace, mismatched run or forbidden capability
- **WHEN** a caller supplies a run from a different workspace or attempts to access an untracked or symbolic file
- **THEN** the request fails before reading or mutating the foreign resource.
