# OpenSpec lifecycle through MCP Lab

OpenSpec owns schema validation, delta merging and archiving. The CLI and MCP
use a registered workspace ID to select the native binary's working directory.

## Private and local stores

Existing local `openspec/` trees keep their current role. With no existing
tree, listing returns an empty result. Initial instructions use a disposable
home. The first successful `openspec_create_change` creates
`$MCP_LAB_STATE_DIR/specs/<workspace-id>/openspec/` and an independent Git
repository in its parent. The source checkout can stay read-only. No agent
setup, Git hooks or symlinks are installed there. The artifact paths returned
by MCP are logical paths relative to the selected home.

Use `workspace_metadata_status` to see the selected location. An incomplete
private store or competing local tree blocks operations. Recover the original
data before retrying. Copying an existing local directory by hand does not
migrate it. Private history travels in registry backups, outside source Git.

Private changes record a Git revision on create and write. A run naming a
private change records that revision and a digest of its change tree,
configuration and live specs. Unrelated drafts can change independently.
Changed requirements need fresh verification before review, publication or
first task closure. Close the task before archiving the change.

## Register a workspace

Every OpenSpec operation uses an ID from MCP Lab's own workspace registry. The registry stores metadata only; it does not scan or read project files during registration.

~~~sh
mcp-lab workspace add my-project /absolute/path/to/project
mcp-lab workspace list
~~~

Copy the workspace ID returned by `workspace add` or `workspace list`, then use it below.

## Commands

The `--root` option selects the MCP Lab installation that owns the pinned OpenSpec binary and local component state. `--workspace-id` selects a previously registered project; a raw path is deliberately not accepted.

~~~sh
# List active changes as JSON.
mcp-lab --root /path/to/mcp-lab openspec list --workspace-id <workspace-id>

# List specs instead of changes.
mcp-lab --root /path/to/mcp-lab openspec list --specs --workspace-id <workspace-id>

# Show a change or spec.
mcp-lab --root /path/to/mcp-lab openspec show greenfield-platform --workspace-id <workspace-id>
mcp-lab --root /path/to/mcp-lab openspec show platform --type spec --workspace-id <workspace-id>

# Strictly validate one change.
mcp-lab --root /path/to/mcp-lab openspec validate greenfield-platform --workspace-id <workspace-id>

# Archive a completed change after reviewing the registered workspace.
mcp-lab --root /path/to/mcp-lab openspec archive completed-change --workspace-id <workspace-id> --confirm
~~~

The operator CLI exposes these bounded operations. MCP additionally supports native change creation, instructions and allowlisted artifact reads and writes. It does not expose arbitrary OpenSpec arguments, shell passthrough, `openspec init`, `openspec update` or unrestricted file generation. Use the upstream tool directly for other documented workflows after reviewing their side effects.

## Archive safety

Archiving merges delta specifications into the workspace's live specs and moves the active change into the archive. It is therefore a mutation, not a read-only status command.

MCP Lab requires all of the following:

- an ID from the MCP Lab workspace registry;
- a registered root that still resolves to its original canonical, non-symlink directory;
- a valid lowercase kebab-case change name;
- an existing, non-symlink `openspec/changes/<name>` directory in the selected home;
- no symlinked `changes/` or `specs/` roots, source spec tree, archive destination or existing destination path that could redirect a delta-spec merge;
- source delta-spec files must not be hard-linked elsewhere, and existing destination spec files must be private regular files;
- the delta-spec scan is streaming and bounded to 4,096 entries and 32 directory levels;
- the explicit `--confirm` flag.

Without `--confirm`, MCP Lab rejects the request before resolving the workspace, checking the installed binary or starting a child process. Before every operation, MCP Lab fingerprints the registered workspace and `openspec/changes/` / `openspec/specs/` roots; it compares those identities again after resolving the pinned binary. Archive additionally fingerprints the active change, delta sources and merge targets. The source-tree walk streams directory entries without materializing whole directories, rejects trees above 4,096 entries or 32 directory levels, and sorts the bounded identity set for deterministic comparison. It rejects symlinked source/destination paths and hard-linked destination spec files. MCP Lab then invokes native `openspec archive <name> --yes`. Native validation remains enabled; MCP Lab never passes `--no-validate`.

## Execution boundary

- Fixed executable: the checksum-verified OpenSpec binary installed in MCP Lab's project-local component state.
- Fixed argv per operation; caller input is limited to a validated item name and enumerated options.
- Explicit cwd resolved from the registered workspace ID.
- Environment allowlist with a fixed system PATH (the binary itself is absolute); update checks and telemetry are disabled for the child process.
- Shared `mcp_lab._process` runner; no second selector/subprocess/process-group implementation.
- 30-second default deadline, 120 seconds for archive and a 1 MB combined stdout/stderr cap.
- Process-group cleanup on success, timeout, output overflow or exceptional exit.
- Native stdout, stderr and exit status are preserved for the operator.

The adapter verifies the installed binary receipt before each operation. It does not install or update OpenSpec automatically.

## Qualification

The CI smoke test registers the active repository in a temporary MCP Lab state directory for list/show/strict-validation, then registers a disposable copy for archive. It never archives the repository's active OpenSpec change. A successful smoke test proves the CLI adapter and pinned native lifecycle work in CI; it does not prove that an unrelated user workspace is valid or ready to archive.

Upstream: [OpenSpec v2.3.0 CLI reference](https://github.com/Fission-AI/OpenSpec/blob/v2.3.0/docs/cli.md). See also ADR 0022 for the adapter boundary.
