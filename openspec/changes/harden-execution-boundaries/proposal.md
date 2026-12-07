# Proposal: Harden execution boundaries

## Why

The qualified broker topology left three security gaps that an operator or a
misbehaving Core could traverse: (1) execution silently fell back to direct
Docker whenever `MCP_LAB_BROKER_SOCKET` was absent, so a hardened deployment
could drift into the unhardened path without any explicit decision; (2) the
broker enforced per-worker limits but had no aggregate protection, so an
unbounded coordinator could oversubscribe the host; (3) the broker trusted
the supplied workspace ID for path confinement but never proved that the
worker checkout actually belonged to that workspace, allowing a checkout from
another project to run under a permitted ID.

## What Changes

- Make the execution mode unambiguous and fail closed: broker execution is
  the default and the deployment template selects it explicitly; a missing
  socket or an unavailable broker is an explicit error with no fallback to
  direct Docker. Direct Docker execution requires the explicitly selected
  local development mode.
- Add independent aggregate admission inside the broker: atomic reservations
  against broker-owned totals for concurrent workers, CPU, memory and PIDs,
  released exactly once on completion, failure, cancellation and timeout, and
  reconciled as orphaned on restart.
- Bind every worker checkout to its registered workspace through Git
  provenance: the checkout must be a standalone repository whose HEAD commit
  exists in the workspace object store.
- Template the hardened production topology: Core container in broker mode
  with identical-path state/socket binds and the broker as a deployment-host
  service unit.

## Capabilities

### Modified Capabilities

- host-execution-broker: mandatory hardened execution mode, independent
  aggregate resource admission and worker checkout provenance binding.

## Impact

- Changes the Core execution dispatch, the broker admission path and the
  broker request validation; adds the `broker_reservations` table to the
  existing broker SQLite store (no new database or service binary).
- Adds deployment templates (`compose.yaml` environment and binds,
  `compose.override.yaml` identical-path layout, `deploy/mcp-lab-broker.service`).
- Adds no second scheduler, task manager, MCP registry, snapshot system or
  execution engine; the public MCP tool surface is unchanged.
