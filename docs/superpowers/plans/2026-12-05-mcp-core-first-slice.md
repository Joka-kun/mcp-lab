# MCP Core First Slice Implementation Plan

> **For agentic workers:** Implement task-by-task in the current repository branch. Use the Superpowers TDD and verification-before-completion skills.

**Goal:** Replace the runtime placeholder with the first working MCP Lab Core using the official MCP Python SDK 2.3.0 over STDIO.

**Architecture:** Keep one canonical MCPServer process and the existing operator CLI/tunnel binding. Start with two read-only tools (health and capability inventory); do not add a gateway, database, broker, host shell, Docker socket, or plugin framework.

**Tech Stack:** Python 3.12.16, MCP Python SDK 2.3.0, existing pinned tunnel-client, Docker Compose, GitHub Actions.

**Spec:** `openspec/changes/greenfield-mcp-lab/design.md` and `openspec/changes/greenfield-mcp-lab/specs/platform/spec.md`.

## Global Constraints

- Use the official MCP Python SDK 2.3.0; do not implement MCP protocol framing manually.
- STDIO is the default transport.
- The Core image must not contain Beads, OpenSpec, Codebase Memory or Superpowers payloads.
- Core tools in this slice are read-only and expose no host data or secret material.
- No unrestricted shell, root execution, Docker socket, arbitrary subprocess or public listener.
- Keep Python at 3.12.16 and retain hash-verified, universal dependency locks.
- Superpowers remains an agent-side plugin, not a daemon.
- Do not delete migration files until source references, CI, Docker targets and rollback dependencies are audited.

## Review Focus

1. Legacy `initialize` and current `server/discover` clients must both be supported by the selected SDK; prove real STDIO discovery.
2. STDIO stdout must contain protocol frames only; diagnostics must never corrupt the MCP stream.
3. An invalid profile must fail closed rather than silently fall back to Core.
4. Health/capability output must not include environment variables, paths, credentials, or unsupported capabilities.
5. The public tool catalogue must contain only the two implemented read-only tools; no raw registry or internal tool bypass.

### Task 1: Specify the Core's first public contract

**Files:**
- Modify: `openspec/changes/greenfield-mcp-lab/tasks.md`
- Create: `docs/superpowers/plans/2026-12-05-mcp-core-first-slice.md`

**Interfaces:**
- Public tools: `health() -> str` and `capabilities() -> str`.
- Server factory: `create_server(profile: str | None = None) -> MCPServer`.

- [ ] Confirm the first slice is limited to read-only health and capability inventory.
- [ ] Keep all unimplemented Developer and Infrastructure capabilities explicitly absent, not simulated.

### Task 2: Add failing tests before implementation

**Files:**
- Create: `tests/test_core_server.py`
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Tests import `create_server` from `runtime.server`.
- SDK 2.3.0 test environment is isolated from the legacy SDK 1.30 compatibility test.

- [ ] Test the exact tool names and absence of mutating/host-execution tools.
- [ ] Test health payload, supported profiles and invalid-profile rejection.
- [ ] Test capability inventory contains only implemented read-only capabilities.
- [ ] Run the new test suite in a pinned SDK 2.3.0 environment and confirm it fails because the Core implementation is absent.

### Task 3: Implement the minimal MCP Core

**Files:**
- Create: `runtime/server.py`
- Modify: `compose.yaml` only if profile propagation is needed.

**Interfaces:**
- `create_server(profile: str | None = None) -> MCPServer`
- `health() -> str`
- `capabilities() -> str`
- `main() -> int`

- [ ] Use `MCPServer` from the official SDK and `run_stdio_async()`.
- [ ] Keep protocol output on stdout and diagnostics on stderr.
- [ ] Validate `MCP_LAB_PROFILE` against `core|developer|infrastructure|full`.
- [ ] Expose only read-only health and capability inventory tools.

### Task 4: Promote the SDK 2.3.0 runtime lock

**Files:**
- Modify: `lock-input/requirements.in`
- Modify: `runtime/requirements.lock`
- Modify: `versions/stack.lock.json`
- Modify: `scripts/compile_runtime_lock.sh` only if a small, reusable input override is required.

- [ ] Generate the universal lock using the repository's pinned uv 0.13.13 compiler in CI.
- [ ] Preserve every resolved transitive pin and SHA-256 hash; never hand-edit or guess hashes.
- [ ] Set SDK 2.3.0 to installed/qualified only after real Core STDIO tests and image build pass.
- [ ] Do not claim production_active until a separately approved deployment exists.

### Task 5: Verify the Core in CI and the runtime image

**Files:**
- Modify: `.github/workflows/ci.yml`
- Modify: `Dockerfile` only if the current runtime target omits a required Core file.

- [ ] Run unit/contract tests using the pinned runtime lock.
- [ ] Run `scripts/verify_runtime.py` against `runtime/server.py` with expected tool count 2.
- [ ] Build and smoke-test the runtime image with the actual Core server present.
- [ ] Verify both legacy initialize and SDK v2 discovery compatibility where the existing probe supports them.
- [ ] Retain Compose credential/mount isolation and secret scanning.

### Task 6: Update product status and defer destructive cleanup

**Files:**
- Modify: `README.md`
- Modify: `ROADMAP.md`
- Modify: `openspec/changes/greenfield-mcp-lab/tasks.md`

- [ ] Record only fresh CI and image evidence.
- [ ] Keep the migration scaffold explicitly labelled as temporary maintenance tooling until the new product path replaces it.
- [ ] Perform a separate reference audit before deleting migration scripts, tests, Docker targets or historical evidence.

## Execution Order

1. Tasks 1–2: contract and observed RED.
2. Task 3: minimal Core implementation.
3. Task 4: reproducible dependency promotion.
4. Task 5: real protocol/image verification.
5. Task 6: documentation and next-phase handoff.

## Acceptance

The first slice is accepted only when the Core starts in the runtime image, both tools are discoverable over real STDIO using SDK 2.3.0, the catalogue contains exactly two read-only tools, the complete test suite passes, and CI plus secret scanning pass on the resulting commit. This does not constitute Developer profile, Infrastructure profile or production-release completion.
