# Design: Shared bounded native process supervision

## Context

MCP Lab invokes trusted, version-pinned upstream binaries through adapter-owned fixed argument vectors. The Codebase Memory adapter currently implements its own process-group supervisor. OpenSpec needs the same process-safety behavior, but the shared mechanism should not absorb domain-specific policy.

## Goals

- Drain stdout and stderr concurrently without deadlocks.
- Enforce a finite deadline and at least one explicit output budget.
- Support per-stream and combined output caps.
- Terminate the full child process group after success, timeout, output overflow or another exceptional exit.
- Reap the original child even if it has exited or changed process groups.
- Preserve native exit status and output for adapter-specific interpretation.

## Non-goals

- Arbitrary shell execution or user-controlled command strings.
- Selecting executables or validating workspace paths.
- Defining environment allowlists or timeout budgets for every integration.
- A daemon, process broker, queue or public MCP tool.

## Technical approach

- Add `mcp_lab._process.run_bounded_process` with an explicit argv sequence, cwd, environment mapping, finite timeout and per-stream/total output limits.
- Use `subprocess.Popen` with stdin disabled, separate stdout/stderr pipes, closed inherited descriptors and a new process session.
- Use a selector to drain both pipes concurrently and a monotonic deadline for timeout enforcement.
- Reject invalid argument vectors, non-string environments, invalid limits and calls without an output budget before starting a process.
- Terminate the process group on every exit path and reap the original process.
- Keep adapter-specific executable selection, input validation, environment policy, timeouts, output budgets and domain errors in the adapter.
- Preserve Codebase Memory's existing 2 MiB per-stream output cap.

## Security and failure behavior

No shell is invoked. Invalid inputs fail before process creation. Timeouts and output overflow terminate the process group. A successful leader cannot leave ordinary descendants running in the background. Nonzero exit codes and captured output are returned unchanged for adapter-level error mapping.

## Trade-offs

- The shared helper is intentionally private and narrow; it is not a general process API for tools or agents.
- POSIX process groups are the current Linux-first supervision boundary. Windows Job Object support remains a separate portability task rather than weakening descendant cleanup.
