## ADDED Requirements

### Requirement: Versioned release notes
The release workflow SHALL validate the tag against the package version and use
the matching changelog section for published release notes.

#### Scenario: Mismatched release
- **WHEN** the tag differs from the package version
- **THEN** the release workflow fails before publishing

### Requirement: Public metadata checks
Shared CI SHALL check public documentation and configuration for common
operator-specific paths, private IPv4 addresses and personal email addresses.

#### Scenario: Private metadata in documentation
- **WHEN** a public document contains a private home path
- **THEN** the check fails with the file and line number without printing the value
