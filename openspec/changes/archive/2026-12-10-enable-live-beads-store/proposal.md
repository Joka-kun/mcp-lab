## Why

Beads cannot open embedded Dolt on a read-only project bind even in read-only command mode. The local project owns the authoritative task store.

## What changes

Mount only the database and two existing coordination files for the designated MCP Lab checkout. Reuse the native Beads tool, bound command runner and task authority.

## Capabilities

- developer-ecosystem: scoped access to the existing Beads store.
