# Developer Ecosystem Specification

## Purpose

Provides a reproducible repository-local developer toolchain so fresh checkouts can bootstrap pinned task tools and offline component executables from declared sources.

## Requirements

### Requirement: Reproducible engineering tracker bootstrap

A designated MCP Lab Git checkout SHALL provide an explicit initial setup for its engineering Beads tracker using the repository policy and pinned native component.

#### Scenario: An operator initializes a designated checkout

- **WHEN** the pinned Beads executable is verified and the operator runs repository bootstrap
- **THEN** the local store contains the versioned seed backlog with its stable IDs and dependencies
- **AND** tracked repository files and commit history are preserved

#### Scenario: Initialize with unrelated local edits

- **WHEN** an operator initializes Beads while tracked edits exist outside `.beads`
- **THEN** bootstrap preserves every tracked edit and the current Git commit
- **AND** only ignored Beads task state and repository-local Git exclude metadata may be created
- **AND** bootstrap refuses existing non-ignored changes inside `.beads`

#### Scenario: An operator repeats setup

- **WHEN** the same workspace already contains an initialized Beads store
- **THEN** bootstrap preserves its current task state

### Requirement: Offline developer binaries in the distribution

The MCP Lab Docker image SHALL include the pinned native Developer Ecosystem executables and their integrity receipts outside the persistent state mount.

#### Scenario: An operator starts the packaged image offline

- **WHEN** the image starts with a fresh state volume and networking disabled
- **THEN** MCP Lab can resolve and verify the bundled Beads, OpenSpec and Codebase Memory executables without installation or network requests

#### Scenario: A bundled executable fails verification

- **WHEN** an integrity check finds that a bundled executable differs from its receipt
- **THEN** MCP Lab reports the failure and refuses to execute it

### Requirement: Lightweight component inventory

MCP Lab MUST keep ordinary status and component-inventory requests free from work and side effects used only for artifact installation.

#### Scenario: Inspect component inventory without installing

- **WHEN** an operator requests component status or inventory
- **THEN** MCP Lab does not load installation-only network, archive, temporary-staging or cleanup functionality solely to answer that request
- **AND** does not create temporary files, download artifacts or mutate installation state

### Requirement: Single validated manifest boundary

MCP Lab MUST use the validated component-manifest loader as the sole schema-validation boundary for its returned manifest data.

#### Scenario: Reuse a cached component manifest

- **WHEN** status, inventory or installation code consumes data returned by the component-manifest loader
- **THEN** the validated parse result is reused without repeating schema validation
- **AND** callers cannot mutate the loader's private cached manifest through returned data

### Requirement: Shared component installation evidence

MCP Lab MUST expose one internal verified installation-evidence result for callers that need component identity and integrity digests.

#### Scenario: Resolve an installed component for Codebase Memory

- **WHEN** Codebase Memory requests its installed executable identity
- **THEN** MCP Lab verifies the installation receipt and binary digest once
- **AND** returns the executable path, component version, pinned artifact digest and verified binary digest together
- **AND** Codebase Memory does not reopen or reparse that installation receipt
- **AND** the existing path-only status response remains compatible

#### Scenario: Reject a tampered installation

- **WHEN** secure status or evidence lookup finds a malformed receipt or a binary whose size or SHA-256 differs from its receipt
- **THEN** MCP Lab rejects the installation evidence

### Requirement: Explicit reduced-assurance inventory

MCP Lab MAY skip full executable SHA-256 calculation only for shared CLI/MCP status and MCP developer-component inventory, and MUST label those results as not integrity-verified.

#### Scenario: Fast CLI and MCP status

- **WHEN** the shared status snapshot builds CLI or MCP status
- **THEN** MCP Lab checks the installation receipt, layout, binary type, size and executable metadata
- **AND** skips only the full executable SHA-256 calculation
- **AND** reports `component_integrity_status="not_checked"` without implying cryptographic binary integrity

#### Scenario: Fast MCP component inventory

- **WHEN** MCP developer-component inventory uses reduced-assurance lookup
- **THEN** MCP Lab checks the receipt, binary type, size, executable metadata and installation layout
- **AND** skips only the full executable SHA-256 calculation
- **AND** reports `integrity_verified=false` for installed binaries
- **AND** preserves full-verification defaults for operator CLI status and Codebase Memory evidence

### Requirement: Single-pass state-directory inspection
MCP Lab MUST resolve component payload state relative to the selected project checkout and distinguish missing paths from symlinks, non-directories and inspection errors without following unsafe path segments.

#### Scenario: Inspect component installation state
- **WHEN** MCP Lab checks a versioned component installation directory for a selected project
- **THEN** each existing path segment is inspected once without following symlinks
- **AND** symlinked and non-directory segments are rejected
- **AND** traversal stops at the first missing segment

### Requirement: Reuse common component-state root within one inventory request
MCP Lab MUST reuse the selected project's common component-state root lookup within one inventory request while rechecking filesystem identity on later requests.

#### Scenario: Inventory multiple executable components
- **WHEN** one inventory request checks multiple executable components for an explicit project root
- **THEN** MCP Lab inspects that project's common `.state/components/` prefix once
- **AND** checks each component/version suffix independently without following symlinks
- **AND** performs filesystem checks again on the next inventory request

### Requirement: Bounded native OpenSpec lifecycle

MCP Lab MUST expose pinned OpenSpec operations through fixed bounded requests and preserve the upstream tool as the authority for specification semantics.

#### Scenario: Inspect a registered OpenSpec workspace

- **WHEN** an operator lists changes/specs or shows a named item using a registered workspace ID
- **THEN** MCP Lab revalidates the canonical workspace and invokes the pinned OpenSpec binary with fixed non-interactive JSON arguments
- **AND** returns the native output and exit status

#### Scenario: Strictly validate a change

- **WHEN** an operator validates a named change in a registered workspace
- **THEN** MCP Lab invokes native strict validation without bypassing validation or altering workspace files

#### Scenario: Archive without confirmation

- **WHEN** an operator requests archive without the explicit confirmation flag
- **THEN** MCP Lab rejects the request before workspace resolution or process execution
- **AND** leaves the active change and live specifications unchanged

#### Scenario: Archive a confirmed completed change

- **WHEN** an operator supplies a registered workspace ID, a valid active change and explicit confirmation
- **THEN** MCP Lab invokes native OpenSpec archive with validation enabled
- **AND** OpenSpec performs its native delta merge and archive operation

#### Scenario: Reject unsafe or unbounded operations

- **WHEN** a workspace or change path is unsafe, a name is invalid, an installed-binary receipt is invalid, the process times out or output exceeds its configured cap
- **THEN** MCP Lab refuses or terminates the operation without invoking a shell or silently retrying with weaker validation

#### Scenario: Reject redirected archive targets

- **WHEN** an active change contains symlinked or hard-linked delta specs, the archive directory is a symlink, or a destination spec path is a symlink or hard link
- **THEN** MCP Lab rejects the archive before native execution
- **AND** no path outside the selected registered workspace is modified

#### Scenario: Revalidate archive targets before launch

- **WHEN** an active change directory, delta spec or destination path is replaced during pinned-binary lookup
- **THEN** MCP Lab revalidates the workspace and archive targets immediately before launch
- **AND** rejects the operation if filesystem identity changed or a target is unsafe

#### Scenario: Bound archive-tree inspection

- **WHEN** an archive change exceeds 4,096 delta-tree entries or 32 directory levels
- **THEN** MCP Lab rejects the archive before binary lookup or native execution
- **AND** does not materialize an unbounded directory listing

### Requirement: Build and execution diagnostics

MCP Lab SHALL let an operator identify the running build and the current execution load: the build Git SHA, the state schema version, the MCP interface version, and separate counts of queued runs, running runs and active worker capacity. Connected MCP clients SHALL be accounted independently of Docker containers.

#### Scenario: The operator inspects the build identity

- **WHEN** the operator runs the diagnostic command
- **THEN** MCP Lab reports the checkout Git SHA (or an explicit unknown marker), the SQLite schema version and the MCP interface version
- **AND** the lightweight MCP status snapshot resolves no subprocess for these fields

#### Scenario: The operator inspects execution load

- **WHEN** a status request includes execution accounting
- **THEN** MCP Lab reports the queued run count, the running run count and the detected concurrent worker capacity as separate fields
- **AND** the counts come from the shared execution state without reading run artifacts

#### Scenario: Many clients share one system

- **WHEN** sixteen independent MCP client sessions connect to the same state directory
- **THEN** each session initializes and lists tools independently
- **AND** the sessions occupy no worker slots until they start runs

### Requirement: Immutable build identity

MCP Lab SHALL report the identity of the build actually running — the Git
SHA stamped at build time, the product version, the MCP contract version,
the SQLite schema version and the Docker image identity when reliably
available — without resolving a Git subprocess on every status request and
without inferring the installed build from the HEAD of an arbitrary
checkout.

#### Scenario: The operator checks the running build

- **WHEN** a status or diagnostic request asks for the build identity
- **THEN** MCP Lab reports the stamped identity fields, or an explicit
  unknown marker when the build was not stamped
- **AND** no Git subprocess is spawned for the lightweight status snapshot

#### Scenario: A checkout differs from the installed build

- **WHEN** an operator diagnostic compares the checkout HEAD against the
  stamped build identity
- **THEN** MCP Lab reports the drift explicitly instead of substituting the
  checkout HEAD for the installed build identity

### Requirement: Bounded Codebase Memory Scout query session
MCP Lab MUST perform graph coverage validation and the requested graph operation through one on-demand Scout MCP session for each registered-workspace query.

#### Scenario: Search or trace a fresh workspace
- **WHEN** a caller requests a Codebase Memory search or trace for a registered workspace with fresh receipt and requested coverage
- **THEN** MCP Lab validates coverage and runs the requested graph operation through one pinned Scout MCP session
- **AND** returns the existing MCP Lab tool response shape

#### Scenario: Reject stale, incomplete or tampered evidence
- **WHEN** the workspace revision, requested coverage, installed component receipt or binary integrity check is invalid
- **THEN** MCP Lab refuses the graph operation and returns its existing domain error without using a weaker fallback

#### Scenario: Close the scoped native session
- **WHEN** the graph request succeeds, fails, times out or is cancelled
- **THEN** MCP Lab closes the Scout session and reaps its child process and descendants within the configured bounded cleanup
- **AND** the request-scoped child, coordination daemon and runtime socket are gone after bounded cleanup when no other native client is active
- **AND** an empty owner-only runtime directory may remain for reuse

#### Scenario: Bound session inputs and outputs
- **WHEN** MCP Lab starts a Scout session for a graph request
- **THEN** it uses the pinned executable, selected registered workspace as cwd and allowed root, fixed tool names and structured arguments
- **AND** preserves finite operation deadlines and bounded result sizes

### Requirement: Embedded Beads store access is scoped

The deployment-host Core SHALL use the designated checkout's existing Beads database and coordination files. Writable project mounts SHALL be limited to that database and its two gate files.

#### Scenario: Read ready tasks through MCP

- **WHEN** an authorized client queries the registered MCP Lab workspace
- **THEN** the shared Beads adapter reads the authoritative ready queue through both existing gates
- **AND** the surrounding repository remains mounted read-only

### Requirement: Project-local component payloads
MCP Lab SHALL store newly installed native component payloads in the selected project's `.state/components/` tree, independently of the SQLite registry directory.

#### Scenario: Install a component for an explicit project
- **WHEN** an operator installs a pinned native component for a selected project checkout
- **THEN** the executable and integrity receipt are written under that checkout's `.state/components/`
- **AND** registry SQLite files and other projects' component state remain unchanged

#### Scenario: Inspect a project with an unavailable registry
- **WHEN** the registry path is unavailable but the selected project is readable
- **THEN** component inventory checks the selected project's `.state/components/` independently
- **AND** status reports registry counts as unavailable or unknown without failing the entire response

### Requirement: Legacy component installation compatibility
MCP Lab SHALL discover valid existing bundled and legacy state-directory component installations before attempting another download.

#### Scenario: Reuse a legacy installation
- **WHEN** an operator inspects or installs a component and a valid receipt and executable exist only in the legacy registry-side component directory
- **THEN** MCP Lab returns and verifies that existing executable
- **AND** it does not move, overwrite, or redownload the installation

#### Scenario: Prefer project-local installation when both paths exist
- **WHEN** valid installations exist in both the project-local and legacy paths for the selected version
- **THEN** MCP Lab uses the project-local installation
- **AND** leaves the legacy installation untouched
