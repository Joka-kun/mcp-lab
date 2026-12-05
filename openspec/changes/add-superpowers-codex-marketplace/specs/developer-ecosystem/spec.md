# Developer Ecosystem Specification

## ADDED Requirements

### Requirement: Pinned agent-side Superpowers discovery

MCP Lab MUST expose the pinned Superpowers plugin through a supported repository-scoped agent marketplace without treating it as a daemon or MCP service.

#### Scenario: Codex discovers the pinned plugin

- **WHEN** an operator opens a trusted MCP Lab repository in a supported Codex client
- **THEN** the repository marketplace exposes the Superpowers plugin from the exact commit in the component lock
- **AND** the upstream plugin manifest version matches the pinned component version

#### Scenario: Plugin installation requires operator action

- **WHEN** the marketplace is loaded
- **THEN** Superpowers is available for explicit installation
- **AND** MCP Lab does not automatically install or enable it
- **AND** MCP Lab does not modify user-level agent configuration

#### Scenario: Upstream package pin is invalid

- **WHEN** the marketplace points to a different commit, the plugin version differs, or a required skill manifest is missing
- **THEN** CI rejects the integration
- **AND** Superpowers remains unqualified

#### Scenario: Agent harness acceptance

- **WHEN** a clean supported Codex profile installs the plugin and starts a new session
- **THEN** the harness discovers the `using-superpowers` bootstrap and required engineering skills
- **AND** MCP Lab records real harness evidence separately from static package-integrity checks
