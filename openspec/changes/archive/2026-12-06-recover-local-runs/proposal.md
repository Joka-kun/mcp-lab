# Recover local runs

## Why

An interrupted coordinator must preserve queued work and its verification history.

## What Changes

Persist execution transitions in SQLite, resume interrupted attempts through a local worker loop and support offline Docker execution.

## Capabilities

### New capabilities

- `local-run-recovery`: durable execution, recovery and worker isolation.

### Modified capabilities

None.
