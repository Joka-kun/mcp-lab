# ADR 0001: Start as a modular monolith

- **Status:** Accepted
- **Date:** 2026-12-04

## Context
The platform needs a unified release process and shared contracts across MCP transport, agents, memory, tool execution, integrations and operations. Splitting capabilities into independent services too early creates deployment and versioning overhead before boundaries are proven.

## Decision
Start with a modular monolith and explicit internal interfaces. Permit separate deployable processes only when isolation, scaling, independent lifecycle or fault containment requires them.

## Consequences
- One repository, shared CI and a single release identity.
- Internal modules have explicit ownership and contracts.
- Process boundaries are deliberate architecture decisions, not folder names.
- Future service extraction must preserve contracts and include operational and recovery tests.
