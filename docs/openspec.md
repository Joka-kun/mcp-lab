# OpenSpec lifecycle through MCP Lab

OpenSpec remains the authoritative specification/change engine. MCP Lab does not reimplement its schemas, validators, delta merge or archive format. The local CLI invokes the pinned standalone OpenSpec binary with a fixed argument vector inside an explicitly selected workspace.

## Commands

The `--root` option selects the MCP Lab installation that owns the pinned OpenSpec binary and local component state. `--workspace` selects the project whose OpenSpec files will be read or changed.

~~~sh
# List active changes as JSON.
mcp-lab --root /path/to/mcp-lab openspec list --workspace /path/to/project

# List specs instead of changes.
mcp-lab --root /path/to/mcp-lab openspec list --specs --workspace /path/to/project

# Show a change or spec.
mcp-lab --root /path/to/mcp-lab openspec show greenfield-platform --workspace /path/to/project
mcp-lab --root /path/to/mcp-lab openspec show platform --type spec --workspace /path/to/project

# Strictly validate one item.
mcp-lab --root /path/to/mcp-lab openspec validate greenfield-platform --workspace /path/to/project

# Archive a completed change after reviewing the target workspace.
mcp-lab --root /path/to/mcp-lab openspec archive completed-change --workspace /path/to/project --confirm
~~~

The adapter supports only these bounded operations. It does not expose arbitrary OpenSpec arguments, shell passthrough, `openspec init`, `openspec update` or change generation. Use the upstream tool directly for other documented workflows after reviewing their side effects.

## Archive safety

Archiving merges delta specifications into the workspace's live specs and moves the active change into the archive. It is therefore a mutation, not a read-only status command.

MCP Lab requires all of the following:

- an explicit `--workspace` path;
- a valid lowercase kebab-case change name;
- an existing, non-symlink active change directory;
- no symlinked source spec tree, archive destination, or existing destination path that could redirect a delta-spec merge; existing spec files must not be hard-linked elsewhere;
- the explicit `--confirm` flag.

Only after these checks does MCP Lab invoke the pinned native command `openspec archive <name> --yes`. Native validation remains enabled; MCP Lab does not pass `--no-validate` or silently skip spec updates. Without `--confirm`, no OpenSpec process is started.

## Execution boundary

- Fixed executable: the checksum-verified OpenSpec binary installed in MCP Lab's project-local component state.
- Fixed argv per operation; caller input is limited to a validated item name and enumerated options.
- Explicit workspace cwd; no shell is invoked.
- Environment allowlist; update checks and telemetry are disabled for the child process.
- 30-second default deadline, 120 seconds for archive, and a 1 MB combined stdout/stderr cap.
- The shared internal mcp_lab._process runner drains both streams and terminates the process group on success, timeout, output-limit violation or other exceptional exit. OpenSpec retains its own timeout and combined-output budgets.
- Native stdout, stderr and exit status are preserved for the operator.

The adapter verifies the installed binary receipt before each operation. It does not install or update OpenSpec automatically.

## Qualification

CI tests list/show/strict-validation against the active project and archives a disposable copy of a completed change. The repository's active OpenSpec change is never archived by CI. A successful smoke test proves the CLI adapter and pinned native lifecycle work in CI; it does not prove a user's unrelated workspace is valid or ready to archive.

Upstream: [OpenSpec v2.3.0 CLI reference](https://github.com/Fission-AI/OpenSpec/blob/v2.3.0/docs/cli.md).
