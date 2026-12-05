# Local Development Workflow Specification

## Purpose

Runs local repository work in resumable isolated checkouts and returns a verified patch with evidence without requiring GitHub access.

## Requirements


### Requirement: Resume work in an isolated local checkout

MCP Lab SHALL persist the user request, workspace ID, source commit, verification command and attempt state. It SHALL apply changes in a separate local Git checkout without changing the registered worktree.

#### Scenario: Operator supplies a candidate without GitHub

- **WHEN** an operator starts a run for a registered local Git repository and resumes it with a patch
- **THEN** MCP Lab applies the patch to an isolated checkout of the recorded base commit and runs the configured check
- **AND** a passing check exposes a local patch and captured evidence without GitHub credentials

#### Scenario: Trusted local executable supplies the candidate

- **WHEN** an operator explicitly selects an absolute executable for the attempt
- **THEN** the executable receives the local request file and its bounded output is treated as the candidate patch

#### Scenario: A check fails or an attempt is interrupted

- **WHEN** a check fails or a running attempt is interrupted
- **THEN** MCP Lab preserves the run and its attempt evidence
- **AND** another process can resume the saved run within the attempt limit
- **AND** a failing check does not publish a verified patch

#### Scenario: A check changes the candidate

- **WHEN** a check exits successfully but changes the staged tree or tracked working files
- **THEN** MCP Lab rejects the result and retains evidence for review
