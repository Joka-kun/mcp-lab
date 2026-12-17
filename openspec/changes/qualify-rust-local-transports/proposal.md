## Why

PR #281 has only stdio coverage. Rehearse Streamable HTTP and the command a
host-side Tunnel client would launch without exposing the live Core.

## What Changes

Add explicitly selected, read-only transports bound to a single workspace on
a closed disposable fixture. Reuse the official Rust MCP SDK and canonical Core
catalog. Test both processes from outside the checkout. Do not configure a
tunnel, accept external clients or change release qualification.

## Capabilities

### Modified Capabilities

- developer-control-plane

## Impact

Experimental Rust binary, its lockfile and hermetic transport checks. Python,
Compose, production configuration and the pinned Tunnel client are unchanged.
