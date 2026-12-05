# Spec Delta

## Purpose

Provides a reproducible repository-local developer toolchain so fresh checkouts can bootstrap pinned task tools and offline component executables from declared sources.

## ADDED Requirements

### Requirement: Reproducible engineering tracker bootstrap

A clean MCP Lab Git checkout SHALL provide an explicit initial setup for its engineering Beads tracker using the repository policy and pinned native component.

#### Scenario: An operator initializes a designated checkout

- **WHEN** the pinned Beads executable is verified and the operator runs repository bootstrap
- **THEN** the local store contains the versioned seed backlog with its stable IDs and dependencies
- **AND** tracked repository files and commit history are preserved

#### Scenario: An operator repeats setup

- **WHEN** the same workspace already contains an initialized Beads store
- **THEN** bootstrap preserves its current task state

### Requirement: Offline developer binaries in the distribution

The MCP Lab Docker image SHALL include the pinned native Developer Ecosystem executables and their integrity receipts outside the persistent state mount.

#### Scenario: An operator starts the packaged image offline

- **WHEN** the image starts with a fresh state volume and networking disabled
- **THEN** MCP Lab can resolve and verify the bundled Beads, OpenSpec and Codebase Memory executables without installation or network requests

#### Scenario: A bundled executable fails verification

- **WHEN** an integrity check finds that a bundled executable differs from its receipt
- **THEN** MCP Lab reports the failure and refuses to execute it
