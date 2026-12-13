# Autonomous ChatGPT Developer Agent — implementation contract

**Project:** Joka-kun/mcp-lab
**Implementation PR:** #179
**Status:** source changes are in the PR branch; deployment and hosted acceptance are pending.

## Product intent

The user gives ChatGPT an engineering request in natural language. ChatGPT itself organizes the work, creates and updates native engineering records, reads and changes source files, runs isolated checks, obtains independent review and prepares either a local Git branch or a Draft PR. The user must not manually create routine Beads tasks, OpenSpec changes or index jobs.

## Component ownership

| Component | Sole authority | ChatGPT responsibility |
|---|---|---|
| Beads 1.3.4 | Tasks, dependencies, priority, status, ownership | Search, create, decompose, link, CAS-update and complete |
| OpenSpec 2.3.0 | Requirements and change lifecycle | Create changes, author artifacts, validate and archive |
| Codebase Memory 0.12.1 | Derived code graph and coverage receipts | Check freshness, search/trace and index only a clean exact revision |
| Superpowers 7.0.2 | Pinned engineering skill instructions | Read the relevant upstream skill and apply its method |
| Git | Source history and candidate trees | Inspect status, read files, submit patch and verify the exported tree |
| MCP Lab Core/Broker/Worker | Workspace policy, isolation, runs, audit, local Git branch publication and GitHub export | Execute approved checks and bind review/publication to the verified tree |
| ChatGPT GitHub connector | Remote refs, commits and pull requests | After explicit user confirmation, create the Draft PR and record its receipt |
| SQLite | Run/attempt/lease/receipt metadata | Never mirror Beads task state or OpenSpec specs |

No second tracker, spec engine, index engine, Git engine, snapshot store, scheduler, daemon or database is introduced.

## Autonomous workflow

1. Select the registered workspace; inspect AGENTS.md, README and Git status.
2. Check Codebase Memory receipt and coverage before workspace mutations. Use Scout only when fresh; if stale/missing and the checkout is clean, index the exact expected HEAD now. If already dirty, do not overwrite or index it; use direct source reads.
3. Search Beads for an existing matching issue. Reuse it or create a deterministic idempotent task. Break larger work into native tasks and dependencies.
4. Read the pinned Superpowers skill relevant to the work. Skill content is inert instruction text, never executable code.
5. For significant architecture or multi-module work, create an OpenSpec change, retrieve native instructions, author proposal/design/tasks/spec delta and validate. These planning artifacts are workspace-native and may make the checkout dirty; do not index it afterward. Avoid ceremony for trivial edits.
6. Read source through workspace-scoped file tools, prepare a unified diff and submit the patch as content. Include intended OpenSpec artifact changes explicitly in the candidate patch.
7. ChatGPT lists operator-approved profiles with dev_test_profiles and claims using only a profile_id. The model never supplies a worker image, check argv, executor or local patch path.
8. Broker/Worker applies the patch only in a disposable checkout and runs the approved check.
9. An independent reviewer reviews the exact verified tree.
10. ChatGPT shows the publication preview and obtains explicit user confirmation before any publication write.
11. For a local-only workspace, call `dev_publish_local` with the current attempt token and `confirmed=true`. The Host Execution Broker creates a deterministic branch for that run/attempt after base-HEAD validation, exact-tree verification, project-root and resolved Git-common-directory confinement to the configured catalog, path/mode validation and dirty/untracked/ignored conflict checks. It never checks out the new branch or mutates the current worktree/index; MCP Lab stores the local publication receipt. Do not combine local publication and GitHub publication for one run.
12. For a GitHub-bound workspace, call `dev_publish_export` with the current attempt token. Use the connected GitHub integration (not the network-isolated MCP Core) to fetch the bound repository's default branch, require its head to equal the exported base commit, create a tree from the exported file operations, require the GitHub tree SHA to equal the verified tree, create the deterministic branch and Draft PR, then record it with `dev_record_publication`. Stop if the base moved, tree hashes differ or a branch conflicts.
13. Update Beads and OpenSpec with run ID, base commit and verified-tree receipts. If a local branch was created, include its attempt-bound branch/commit receipt in Beads completion; close Beads only after successful verification and approved review.

## Canonical MCP Interface v9

PR #179 adds 29 developer capabilities to the existing catalog. The resulting 53-tool catalog is identical across full, read-only and project-management connections. Permission ceilings are enforced at invocation: read-only denies state changes, source-file reads and publication handoff; project-management allows only catalog-scoped project attachment. No tool disappears from the advertised schema when a legacy profile is selected.

- Parallel candidates: claim independent Beads tasks against the same recorded Git base and submit/review them concurrently; a Worker is not an independent AI model. The MCP SDK already uses AnyIO worker threads. Configure the dedicated submit/review limiter with MCP_LAB_DEV_MAX_INFLIGHT (0 = derive from PID budget, positive = operator override). Broker admission, attempt ownership and verified publication remain authoritative; queued retries need the existing workflow coordinator. Check conflicts against the current base before combining candidates.
- Beads: dev_task_search, dev_task_create, dev_task_update, dev_task_dependency; existing dev_tasks and ownership/completion lifecycle remain. Native reads and writes hold the shared maintenance barrier and a shared per-workspace flock. Read-only lookup opens the workspace lock with `create=false`, so it waits for an active first initialization without creating lock state. First-time external provisioning takes the workspace lock exclusively and publishes an owner-only readiness receipt only after native initialization and store validation succeed. Backup/restore takes the maintenance barrier exclusively. The initialized-store fast path skips only the exclusive provisioning lock.
- Native read diagnostics: dev_tasks, dev_task_search and openspec_list retain their success schemas and surface known failures as MCP tool errors with stable component-prefixed codes (for example `beads.native_read_failed`, `openspec.metadata_missing`, `openspec.timeout`). Error text is static, never copied from native stderr; unknown failures remain masked. A failed read is not an empty task list. Check metadata readiness before retrying or provisioning a workspace.
- Workspace/Git: dev_git_status, dev_read_file, dev_submit_patch. Before authoring, call `workspace_metadata_status` for the registered workspace. It reports missing/incomplete, unsafe, permission-denied, read-only or conflicting Beads/OpenSpec metadata without starting a CLI, creating stores or returning file contents. A ready result is advisory; native calls still verify the operation. For existing inaccessible local Beads, preserve history and use an operator-controlled migration to the native external store. Do not initialize a competing database or make the whole source catalog writable. For OpenSpec, use only a scoped writable metadata route approved by the operator.
- Review/publication handoff: dev_review, dev_publish_preview, dev_publish_export, dev_publish_local, dev_record_publication. The MCP Core never performs GitHub network writes; ChatGPT's connected GitHub integration creates the Draft PR after explicit confirmation. Local Git writes are delegated to the Host Execution Broker, which creates a branch ref only and leaves the current worktree/index untouched.
- Test profiles: dev_test_profiles returns only profile IDs and default flags; worker images and fixed argv remain private to the resolver. dev_claim accepts only a profile ID, never arbitrary commands or images.
- OpenSpec: openspec_list, openspec_show, openspec_instructions, openspec_read_artifact, openspec_validate, openspec_create_change, openspec_write_artifact, openspec_archive.
- Superpowers: developer_skills_list, developer_skill_read.
- Codebase Memory: codebase_status and codebase_index, alongside existing search/trace.
- Workspace/project registration remains CLI-controlled. MCP uses catalog discovery and explicitly selected project attachment; there is no unrestricted workspace_register tool.

All operations are workspace-scoped and bounded. File reads reject traversal, symlink/hardlink/FIFO escapes, ignored files, common credential directories and key files, control directories and oversized/binary files. Git inspection disables external diff/textconv drivers. OpenSpec writes use no-follow directory traversal, atomic replacement and SHA-256 compare-and-swap; artifact reads/writes reject NUL and unsupported control characters. Patch submission accepts up to 2 MiB of UTF-8 unified diff and never writes implementation changes to the original source checkout. Review, export and publication receipts are bound to the current Beads attempt. Beads completion records run ID, base commit and verified tree. Export is available only for an approved review and registered GitHub project binding, requires confirmed=true, and is bounded to UTF-8 regular text files. GitHub writes happen through ChatGPT's connected GitHub integration after explicit confirmation; MCP Lab records the exact PR/commit/tree receipt and requires confirmed=true.

## Bounded publication transport

The existing full dev_publish_export response is unchanged when page_offset is omitted. For clients with response-size limits, set page_offset=0 and confirmed=true. The response format json-utf8-base64-v1 carries at most 8192 decoded bytes, an offset, next_offset, total_bytes, the reviewed tree and a SHA-256 of the entire deterministic UTF-8 JSON export. Decode each Base64 page and concatenate bytes, not independently decoded text. For each continuation supply next_offset and the first page's expected_payload_sha256, with the same run, attempt and confirmation. Verify every offset, length, digest and reviewed tree; when next_offset is null, verify total byte length and SHA-256 before parsing JSON. If the digest changes, discard all pages and restart. Existing file and aggregate export bounds, permissions, review, GitHub binding and exact-tree checks apply on every page. This opt-in fallback revalidates the complete export for each request rather than introducing a mutable cache. It does not publish or alter any files or refs.

## Superpowers pin

15 upstream skill documents are mirrored from obra/superpowers v7.0.2 commit 22f0b463e7a5e579904dd6211a520321035526f7. The upstream MIT license is included. The component manifest records each upstream Git blob SHA, and the MCP reader verifies the content before returning it. A source-level audit on 2026-12-10 compared all 15 vendored files byte-for-byte with that upstream commit and confirmed every manifest blob SHA plus the MIT license. Runtime discovery through the deployed MCP v9 catalog remains pending.

## Operator test-profile configuration

The operator supplies `MCP_LAB_TEST_PROFILES_JSON` to the MCP container as a JSON object whose profile entries contain exactly `worker_image` and `check` (an argv array). Optionally set `MCP_LAB_DEFAULT_TEST_PROFILE`. Docker Compose passes both variables through; it does not invent an image or command. The read-only `dev_test_profiles` tool returns only profile IDs and default flags; it never exposes worker images or argv. `dev_claim` accepts only a profile ID. The host Execution Broker independently checks every selected image against its `--image` allowlist, so each profile image must also be present there. A missing, malformed or unknown profile fails closed. Before invoking the fixed argv, the worker binds `MCP_LAB_ROOT` to its staged `/tmp/work` checkout and `MCP_LAB_STATE_DIR` to ephemeral writable `/tmp/mcp-lab-state`; tests cannot accidentally inspect the image's baked-in product root or persistent state.

Example shape only — replace the image and executable with values already qualified for the operator's worker image:

```json
{
  "python-tests": {
    "worker_image": "mcp-lab:qualified-worker",
    "check": ["/usr/local/bin/python", "-m", "pytest"]
  }
}
```

## Current qualification status

- The PR branch is not deployed. The connected live MCP endpoint reports Core/state ready, but it runs a different build and exposes an older tool schema.
- One live self-hosted isolation proof passed, but it is not linked to a Beads task and has no independent review or publication receipt.
- Full unit tests, native Beads/OpenSpec/Codebase smoke, strict OpenSpec validation and package build remain unverified.
- The live MCP_Lab project attachment is local-only. A GitHub binding is required only for the optional Draft PR path; local branch publication does not require it. The approved MCP_LAB_REVIEWER executable must also be configured and qualified.
- The branch now defines operator-owned `python-unit` and `selfhost-proof` profiles. The candidate must be deployed and the ChatGPT tool catalog refreshed before those profiles can be exercised through the connected endpoint.
- A live acceptance probe for `mcplab-accept` called the currently connected `dev_claim` tool and received the generic error `Error executing tool dev_claim`. A follow-up `dev_context` confirmed the task remains open and no run/ownership was created. Live status still reports MCP interface v7 (build `b92158b0…`), while this candidate implements v9; the live Compose override does not pass the candidate's worker-profile variables. Do not treat this as a test result for the PR branch.
- The base Compose contract passes the optional `MCP_LAB_REVIEWER` value through. It must name an absolute executable path present in the selected worker image; no default or placeholder is supplied. The operator-approved reviewer remains unconfigured and unqualified, so full E2E is still blocked.
- The connected Docker inventory is unavailable because its SSH Docker context is not configured. Host diagnostics show container execution scope and no Docker socket, so no host-side deployment state was inferred or changed.

## Acceptance criteria

- ChatGPT can find or create Beads tasks and create OpenSpec changes without manual user setup.
- ChatGPT can read pinned Superpowers instructions and verify their integrity.
- Codebase Memory refuses stale/missing receipts and indexes only clean exact HEAD.
- File reads, status and patch submission are confined to the selected workspace.
- Add/modify/delete patches are tested in a disposable checkout; original worktree and untracked files remain untouched.
- Stale attempt/base/hash causes a conflict.
- Review and publication are for the exact verified tree. A local-only workspace can create a confirmed attempt-bound branch without changing the worktree/index; a GitHub-bound workspace can create a Draft PR whose tree SHA must equal the verified tree. MCP Lab records the corresponding receipt.
- Beads completion records run/base/verified-tree evidence.
- Full, read-only and project-management connections expose the same 53-tool catalog; runtime permission tests prove that restricted profiles cannot execute writes.
- Native smoke, package build, strict OpenSpec validation and hosted ChatGPT E2E all pass.
