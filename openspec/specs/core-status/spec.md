# core-status Specification

## Purpose

Define consistent registry accounting for the shared CLI and MCP status response.

## Requirements

### Requirement: Status counts reflect a single registry snapshot

CLI and MCP status SHALL report the workspace count and the queued and running workflow counts from one SQLite snapshot, including workflows without a worker image.

#### Scenario: History includes terminal and active workflows

- **WHEN** status is requested for a registry containing workspaces and both active and terminal workflow runs
- **THEN** each counter reflects that snapshot and terminal runs do not contribute to queued or running totals

#### Scenario: Registry is unavailable

- **WHEN** the registry cannot be read
- **THEN** status reports unavailable state, zero registered workspaces and unknown queued and running counts
