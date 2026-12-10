## Why

The hosted client can inspect Beads and code indexes but cannot send a candidate to the Host Execution Broker. Operators also need bounded observations of the physical host, including loaded kernel modules.

## What Changes

- Expose one MCP catalog for registered workspaces with a pinned worker configuration.
- Read committed UTF-8 files, claim a Beads task, submit an inline patch, review the verified tree and preview delivery.
- Keep publication on the authenticated operator channel with an exact reviewed-tree precondition.
- Add a typed Linux module inventory to the existing infrastructure catalog.

## Capabilities

- Modified: developer-control-plane, infrastructure-control.

## Impact

Base revision: 76282710. Verification covers MCP catalog parity and invocation permissions, workspace isolation, inline patch bounds, review and delivery binding, and bounded host inventory. Deployment and hosted acceptance are tracked separately.
