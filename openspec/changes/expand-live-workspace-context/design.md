## Context

PR 318 follows base a52fb8ab. Registration alone does not establish tool readiness.

## Goals / Non-Goals

Reuse existing read adapters. Never initialize stores or index sources on context reads.

## Decisions

Check registration first and release the SQLite reader before nested observations. Use a common response shape across harnesses. Mark restricted sections explicitly and omit raw errors.

## Risks / Trade-offs

Observations are independent and may reflect different moments. Report unavailable sections explicitly.
