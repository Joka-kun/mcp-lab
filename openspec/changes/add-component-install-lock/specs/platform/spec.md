## ADDED Requirements

### Requirement: Concurrent component installation is serialized

MCP Lab MUST serialize installation attempts for the same component version and platform across concurrent processes. The installer MUST acquire a private per-target advisory lock before checking or publishing the installation, MUST revalidate the target after acquiring the lock, and MUST fail closed if the lock file is unsafe.

#### Scenario: Two callers install the same component concurrently

- **WHEN** two MCP Lab bootstrap or install operations request the same component version and platform at the same time
- **THEN** only one caller downloads and publishes the artifact
- **AND** the other caller waits, verifies the completed installation receipt and returns the same installed binary
- **AND** no partial installation is exposed

#### Scenario: Unsafe lock file

- **WHEN** the per-target lock path is a symlink, is not a regular file, is not owned by the current user, or has permissions other than 0600
- **THEN** MCP Lab rejects the installation before downloading or replacing any artifact

#### Scenario: Existing installation is invalid

- **WHEN** a caller acquires the lock and finds an existing target without a valid integrity receipt
- **THEN** MCP Lab refuses to overwrite the target automatically
- **AND** the operator must use an explicit recovery or repair workflow
