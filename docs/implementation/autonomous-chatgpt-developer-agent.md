# Autonomous ChatGPT Developer Agent — implementation contract

**Project:** Joka-kun/mcp-lab  
**Implementation PR:** #179  
**Status:** source changes are in the PR branch; deployment and hosted acceptance are pending.

## Product intent

The user gives ChatGPT an engineering request in natural language. ChatGPT itself organizes the work, creates and updates native engineering records, reads and changes source files, runs isolated checks, obtains independent review and prepares a Draft PR. The user must not manually create routine Beads tasks, OpenSpec changes or index jobs.

## Component ownership

| Component | Sole authority | ChatGPT responsibility |
|---|---|---|
| Beads 1.3.4 | Tasks, dependencies, priority, status, ownership | Search, create, decompose, link, CAS-update and complete |
| OpenSpec 2.3.0 | Requirements and change lifecycle | Create changes, author artifacts, validate and archive |
| Codebase Memory 0.12.1 | Derived code graph and coverage receipts | Check freshness, search/trace and index only a clean exact revision |
| Superpowers 7.0.2 | Pinned engineering skill instructions | Read the relevant upstream skill and apply its method |
| Git | Source history and candidate trees | Inspect status, read files, submit patch and deliver PR |
| MCP Lab Core/Broker/Worker | Workspace policy, isolation, runs, audit and delivery | Execute approved checks and bind review to the verified tree |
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
10. ChatGPT shows the publication preview. Draft PR publication requires explicit user confirmation.
11. Update Beads and OpenSpec with run ID, base commit and verified-tree receipts. Beads completion records all three; close Beads only after successful verification and approved review.

## Canonical MCP tools added in PR #179

- Beads: dev_task_search, dev_task_create, dev_task_update, dev_task_dependency; existing dev_tasks and ownership/completion lifecycle remain.
- Workspace/Git: dev_git_status, dev_read_file, dev_submit_patch.
- Review/delivery: dev_review, dev_publish_preview, dev_publish.
- Test profiles: dev_test_profiles lists only operator-configured worker images and test argv; dev_claim accepts a profile ID, never arbitrary commands or images.
- OpenSpec: openspec_list, openspec_show, openspec_instructions, openspec_read_artifact, openspec_validate, openspec_create_change, openspec_write_artifact, openspec_archive.
- Superpowers: developer_skills_list, developer_skill_read.
- Codebase Memory: codebase_status and codebase_index, alongside existing search/trace.

All operations are workspace-scoped and bounded. File reads reject traversal, symlink/hardlink/FIFO escapes, ignored files, common credential directories and key files, control directories and oversized/binary files. Git inspection disables external diff/textconv drivers. OpenSpec writes use no-follow directory traversal, atomic replacement and SHA-256 compare-and-swap; artifact reads/writes reject NUL and unsupported control characters. Patch submission accepts up to 2 MiB of UTF-8 unified diff and never writes implementation changes to the original source checkout. Review and publish are bound to the current Beads attempt. Beads completion records run ID, base commit and verified tree. Publish uses only the registered GitHub project binding and requires confirmed=true.

## Superpowers pin

15 upstream skill documents are mirrored from obra/superpowers v7.0.2 commit 22f0b463e7a5e579904dd6211a520321035526f7. The upstream MIT license is included. The component manifest records each upstream Git blob SHA, and the MCP reader verifies the content before returning it.

## Operator test-profile configuration

The operator supplies `MCP_LAB_TEST_PROFILES_JSON` to the MCP container as a JSON object whose profile entries contain exactly `worker_image` and `check` (an argv array). Optionally set `MCP_LAB_DEFAULT_TEST_PROFILE`. Docker Compose passes both variables through; it does not invent an image or command. The read-only `dev_test_profiles` tool exposes the configured profiles, and `dev_claim` accepts only a profile ID. The host Execution Broker independently checks every selected image against its `--image` allowlist, so each profile image must also be present there. A missing, malformed or unknown profile fails closed.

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

- Code and unit/integration tests have been added to the PR branch.
- The active OpenSpec change is autonomous-chatgpt-developer-agent.
- The first GitHub Actions attempt failed before executing any job steps; logs were unavailable. This is not a test result.
- Full unit tests, native Beads/OpenSpec/Codebase smoke, strict OpenSpec validation and package build remain unverified.
- No deployment to the mini-PC and no hosted ChatGPT end-to-end acceptance have been performed.
- Operator configuration still required: approved MCP_LAB_REVIEWER executable, registered GitHub project binding and qualified worker/test image policy.
- The Home Lab connector is not used as evidence for MCP Lab.

## Acceptance criteria

- ChatGPT can find or create Beads tasks and create OpenSpec changes without manual user setup.
- ChatGPT can read pinned Superpowers instructions and verify their integrity.
- Codebase Memory refuses stale/missing receipts and indexes only clean exact HEAD.
- File reads, status and patch submission are confined to the selected workspace.
- Add/modify/delete patches are tested in a disposable checkout; original worktree and untracked files remain untouched.
- Stale attempt/base/hash causes a conflict.
- Review is for the exact verified tree; publication requires approved review and explicit confirmation.
- Beads completion records run/base/verified-tree evidence.
- Full/read-only MCP profiles, native smoke, package build, strict OpenSpec validation and hosted ChatGPT E2E all pass.
