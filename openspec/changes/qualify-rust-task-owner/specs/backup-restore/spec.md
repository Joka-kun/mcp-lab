## ADDED Requirements

### Requirement: Disposable Rust generation recovery

The experimental owner SHALL coordinate backup and confirmed restore under its exclusive maintenance barrier and reject unverified, cross-root and incompatible state.

#### Scenario: The operator confirms a verified backup

- **WHEN** all registered native stores and the staged registry, runs and Codebase Memory pass validation
- **THEN** the complete staged generation replaces the active one atomically, retaining the previous one for rollback

#### Scenario: Verification or staging fails

- **WHEN** any input check or staging operation fails
- **THEN** the original active generation remains selected
