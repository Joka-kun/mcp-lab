## Context

Base 2fca474b. The live catalog and task client disagree on store location.

## Goals / Non-Goals

Reuse existing data. Do not initialize a replacement or change Docker privileges.

## Decisions

Pin the directory by descriptor. Hold the maintenance barrier before the workspace gate. Reject ambiguous stores. Preserve digest verification and sealed binary execution.

## Risks / Trade-offs

Namespace support remains a deployment prerequisite. Verify with disposable data before rollout.
