# Current runtime baseline

**Snapshot date:** 2026-12-04  
**Purpose:** record verified integration constraints before consolidating implementation.

## Runtime shape

- The current service is an MCP stdio server built on FastMCP.
- Production uses Python 3.12 and MCP Python SDK v1.30.0.
- The active connector surface has 74 tools registered through 37 registrar modules.
- The surface includes general environment operations, one SSHFS recovery operation and domain-specific tools.
- The current process is launched by the existing system-scope tunnel service; it is not an HTTP MCP endpoint.
- The runtime uses a pinned container base image. Its digest must be inventoried before any new image is proposed.

These figures describe the observed baseline, not a target design. MCP Lab must not preserve a tool merely because it exists today; every capability needs an owner, contract, permission model and test.

## Concurrency finding

Concurrent read-only MCP calls have produced initialization/remote-response failures, while a sequential read-only call succeeded in the same observation window. The failure is confirmed; its root cause is not.

The current implementation contains synchronous handlers and blocking subprocess calls. Event-loop blocking is a plausible contributor, but a connector/session race or tunnel reconnect issue has not been ruled out.

Required investigation:

1. Reproduce with a raw MCP client against the same stdio process.
2. Separate initialize/session negotiation from tool-call concurrency.
3. Measure handler duration and identify blocking subprocess/file operations.
4. Compare bounded thread offload for synchronous handlers against the current behavior.
5. Test cancellation, timeout, reconnect and duplicate-response handling.
6. Only then compare an isolated SDK v2 candidate.

Do not treat an SDK major upgrade as an automatic fix for transport or session failures.

## Compatibility boundary

- Production MCP SDK remains v1.30.0.
- MCP SDK v2.3.0 is a candidate only.
- The candidate target is an isolated Python 3.12.16 environment.
- Acceptance requires dependency/import checks and the existing 42-tool read-only stdio contract.
- No production lockfile, virtual environment, source file or running service changes until a separate migration is reviewed and approved.

See [the component lock](../../versions/stack.lock.json) and [compatibility matrix](../../versions/compatibility.json).

## Security and operations constraints

- Existing user-scoped and privileged file operations are separate authorization domains. They must not be merged into a confused-deputy API.
- The owner-enrolled host execution path is effectively root-equivalent and is excluded from generic development automation.
- No generic shell, arbitrary Docker command or unrestricted production deploy is part of MCP Lab's design.
- Keep the existing system-scope tunnel and production runtime untouched during source inventory and candidate testing.
- A source release that changes the active MCP server requires backup, exact source/artifact hashes, protocol and tool-contract tests, an explicit cutover plan and a tested rollback path.

## Next optimization target

The first runtime optimization should be a measured, isolated concurrency investigation. Establish p50/p95/p99 latency, timeout/error rate, CPU/RAM use and behavior under parallel read-only calls before changing handlers or transport architecture.
