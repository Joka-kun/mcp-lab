## ADDED Requirements

### Requirement: Workspace integration preview
The system SHALL collect compatible unpublished approved Worker results for one registered workspace into one unverified patch with source run and Bead identifiers. It SHALL preserve the checkout, source reviews and task state.

#### Scenario: Common update
- **WHEN** two to eight approved results share a project and current base
- **THEN** the operator receives one replayable patch and proposed tree requiring fresh verification and review

#### Scenario: Unsafe combination
- **WHEN** evidence changes, a review mismatches its tree, or patches conflict
- **THEN** integration fails without publishing or returning a partial update

#### Scenario: Automatic refresh
- **WHEN** additional approved results arrive while the integration service is running
- **THEN** the service automatically refreshes the single proposal for the workspace, invalidates stale output and keeps failures isolated by workspace
