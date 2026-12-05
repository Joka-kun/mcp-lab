# Design: Shared bounded native process runner

## Goals

- Centralize OS-level subprocess lifecycle behavior.
- Preserve adapter-specific command allowlists and security policies.
- Bound time and memory use while draining both output streams concurrently.
- Terminate descendants even when the CLI leader exits first and a child retains inherited pipes.

## Non-goals

- A general shell, command-execution or arbitrary argv MCP tool.
- A process supervisor daemon.
- A new public MCP tool or user-facing configuration option.
- Changing Codebase Memory or OpenSpec upstream semantics.

## Design

The internal process module accepts an already constructed argument vector, explicit working directory, complete child environment, timeout and output limits. It uses Popen with shell disabled, stdin set to DEVNULL, captured stdout/stderr, closed inherited descriptors and a new process session. A selector drains both streams concurrently. A monotonic deadline applies to both stream draining and process exit.

The helper supports a per-stream output cap and an optional aggregate cap. Codebase Memory continues to use its existing 2 MiB limit per stream. OpenSpec uses its existing 1 MB total limit by setting both limits to 1 MB.

The helper returns the native return code and decoded output. Codebase Memory continues to raise CodebaseMemoryError on nonzero exit; OpenSpec continues to return OpenSpecResult so its CLI can preserve the upstream exit code and output.

On timeout, output overflow or any adapter exit, the helper sends SIGTERM to the process group, waits briefly, and sends SIGKILL to remaining descendants. It does not create a daemon or keep any process alive after the call.

## Security and failure behavior

- Reject command strings, empty argument vectors and NUL-containing arguments.
- Never invoke a shell.
- Keep cwd and environment construction in the calling adapter.
- Fail closed on output overflow and deadline expiry.
- Do not leak inherited stdin or file descriptors.
- Do not silently retry with weaker limits.
