## Why

The Rust experiment currently models task discovery using issues.json. A migration rehearsal needs native Beads dependency resolution from a real embedded Dolt store.

## What Changes

Use the pinned native Beads executable for dev_tasks and dev_task_search on a closed disposable store. Refuse fixture writes through the snapshot adapter. Keep live task state and routing unchanged.

## Capabilities

### New Capabilities

### Modified Capabilities

- developer-control-plane

## Impact

Rust stdio qualification, Linux amd64 sandbox and native fixture tests only.
