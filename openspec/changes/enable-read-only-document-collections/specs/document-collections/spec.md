## ADDED Requirements

### Requirement: Operator-configured document collections are opt-in and read-only

The system SHALL treat document collections as empty unless an operator explicitly configures one or more collection roots. It SHALL expose only collection discovery, bounded listing, and bounded text reading. It SHALL NOT modify collection files.

#### Scenario: No roots are configured
- **WHEN** an operator has not configured any document roots
- **THEN** `documents_collections` returns an empty inventory and no implicit filesystem locations are accessible

### Requirement: Collection operations have matching full-MCP and CLI behavior

The system SHALL provide `documents_collections`, `documents_list`, and `documents_read` to full MCP clients and equivalent CLI operations with the same input validation, limits, and read semantics. The system SHALL deny these operations to restricted MCP clients at invocation without leaking document or collection content.

#### Scenario: Restricted client attempts a read
- **WHEN** a restricted MCP client invokes a document collection operation
- **THEN** the operation is denied without returning document contents

#### Scenario: Full client and CLI read the same document
- **WHEN** a full MCP client and the CLI request the same permitted relative document
- **THEN** both apply identical root confinement, size bounds, UTF-8 validation, and read-only semantics

### Requirement: Document access is confined and fail-closed

The system SHALL accept only paths relative to explicitly configured operator roots and SHALL traverse them using descriptor-relative, no-follow operations. It SHALL reject traversal, symlinks, non-regular files, files with link count other than one, blocked secret-file names, invalid UTF-8, and content exceeding configured byte limits. It SHALL bound listing and reading work.

#### Scenario: Path escapes or changes through a symlink
- **WHEN** a requested path contains traversal or a path component is a symlink, including one substituted during traversal
- **THEN** the request is rejected without opening content outside the selected root

#### Scenario: File is unsafe, secret, invalid, or oversized
- **WHEN** a requested entry is blocked by the secret-file policy, is not a regular single-link file, is invalid UTF-8, or exceeds the read limit
- **THEN** the request fails closed and returns no document content

### Requirement: Document content is not logged or mounted beyond Core

The system SHALL NOT include document contents in logs, diagnostics, or error messages. If Compose mounts are configured, it SHALL mount only explicitly selected roots read-only into Core, never into Broker or Worker. No such mount SHALL exist by default.

#### Scenario: Read succeeds or fails
- **WHEN** a collection read succeeds or encounters an error
- **THEN** logs and diagnostics contain no document bytes

#### Scenario: Optional Compose mount is enabled
- **WHEN** an operator explicitly configures collection roots for Compose
- **THEN** only Core receives those roots as read-only mounts and the default configuration remains unmounted
