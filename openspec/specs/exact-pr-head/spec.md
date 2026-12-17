# Exact PR Head Specification

## Purpose

Ensures CI results are trusted only for the exact revision recorded in a delivered workflow and detects changed heads or incomplete checks before reporting a pass.

## Requirements

### Requirement: Read CI evidence for the published revision
MCP Lab SHALL inspect CI for the exact revision recorded in a delivered workflow.

#### Scenario: Required checks passed on the published revision
- **WHEN** the current PR head matches the delivery and every named required check succeeded on that head
- **THEN** the CLI reports passing evidence for the delivered commit

#### Scenario: The PR head changed or evidence is incomplete
- **WHEN** the PR head differs from the delivery, or required checks are missing, pending or failed
- **THEN** the CLI reports the corresponding state without granting a pass or changing local verification
