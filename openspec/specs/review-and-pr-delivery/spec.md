# Review and PR Delivery Specification

## Purpose

Separates review and optional GitHub draft delivery from code execution while binding both decisions to the tested tree and requiring explicit publication confirmation.

## Requirements


### Requirement: Review and deliver a tested local candidate

MCP Lab SHALL bind review and optional PR publication to the verified tree.

#### Scenario: An independent reviewer checks a tested patch

- **WHEN** a verified run is submitted to a separately selected local reviewer executable
- **THEN** the reviewer receives the request and verified patch in a fresh checkout without implementation logs
- **AND** its verdict is stored for that exact tree

#### Scenario: The reviewer requests changes

- **WHEN** the reviewer returns a request for changes
- **THEN** the operator can supply a replacement candidate for verification and fresh review within the run's attempt limit

#### Scenario: The operator approves GitHub delivery

- **WHEN** a verified and reviewer-approved run is published with explicit confirmation
- **THEN** MCP Lab checks the destination's base revision, pushes a change-specific branch, and creates a draft PR
- **AND** retrying publication reuses matching remote changes and refuses to replace a different commit

#### Scenario: Another run verifies the same change

- **WHEN** another approved run publishes the same tree against the same base revision and destination
- **THEN** it reuses the same branch and existing PR

### Requirement: Read-only reconciliation

The system SHALL reconcile a persisted publication intent without pushing or creating a pull request.

#### Scenario: GitHub creates a draft but the response is lost

- **WHEN** the operator reconciles the recorded intent
- **THEN** the system records the existing pull request only if the destination, head branch and commit match
- **AND** leaves the intent pending if GitHub has no matching pull request
